"""CLI entrypoints for codex-trader."""

from __future__ import annotations

import logging
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import typer

from codex_trader.adapters.alpaca.client import AlpacaGateway
from codex_trader.config.settings import (
    AppConfig,
    historical_level_detection_config,
    load_config,
)
from codex_trader.domain.models import Candle, OptionContract, OptionQuote, OptionRight
from codex_trader.reporting.live_report import (
    build_live_session_audit,
    build_live_session_report,
    export_live_session_report_markdown,
    export_live_trade_steps_csv,
    render_live_order_table,
    render_live_session_audit_checks,
    render_live_session_audit_summary,
    render_live_session_event_table,
    render_live_session_summary,
    render_live_trade_report_table,
    render_live_trade_step_table,
)
from codex_trader.reporting.live_validation import (
    build_live_execution_validation_report,
    render_live_execution_validation_details,
    render_live_execution_validation_summary,
)
from codex_trader.reporting.portfolio_report import (
    build_portfolio_day_reports,
    build_portfolio_period_reports,
    export_portfolio_day_reports_csv,
    export_portfolio_report_markdown,
    render_portfolio_day_report_table,
    render_portfolio_period_report_table,
)
from codex_trader.reporting.summary import (
    render_daily_backtest_summary,
    render_live_trading_summary,
    render_portfolio_range_summary,
    render_portfolio_run_summary,
    render_range_backtest_summary,
    render_replay_summary,
    render_stream_channel_status,
    render_stream_smoke_summary,
)
from codex_trader.reporting.trade_plan import (
    export_trade_plan_markdown,
    render_historical_level_snapshot_summary,
    render_historical_level_snapshot_table,
    render_trade_plan_levels,
    render_trade_plan_scenarios,
    render_trade_plan_summary,
)
from codex_trader.services.backtest import (
    BacktestConfig,
    DailyBacktestResult,
    RealDataBacktestService,
    StoredDataBacktestService,
)
from codex_trader.services.ingestion import IngestionService
from codex_trader.services.live_trading import LiveTradingConfig, LiveTradingService
from codex_trader.services.planning import PlanningService
from codex_trader.services.portfolio_backtest import (
    PortfolioSelectorConfig,
    StoredPortfolioBacktestService,
)
from codex_trader.services.replay import ReplayService
from codex_trader.services.stream_smoke import StreamSmokeConfig, StreamSmokeService
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.trend_pullback import StrategyConfig
from codex_trader.utils.options import format_option_symbol, format_option_text
from codex_trader.utils.time import current_market_date, to_market_time

app = typer.Typer(help="CLI for codex-trader.")
LIVE_ENGINE_LOGGER = logging.getLogger("codex_trader.live_engine")


@app.command("doctor")
def doctor() -> None:
    """Validate local configuration and show the active trading mode."""
    config = load_config()
    typer.echo(f"paper={config.alpaca.paper} base_url={config.alpaca.base_url}")
    typer.echo(f"market_timezone={config.market_timezone}")
    typer.echo(f"database={config.storage.database_path}")
    typer.echo(f"historical_level_lookback_days={config.historical_level_lookback_days}")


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


@app.command("stream-smoke")
def stream_smoke(
    underlying: str = "SPY",
    expiration: str | None = None,
    duration_seconds: float = 10.0,
    option_symbols: str = "",
    option_contract_limit: int = 2,
    stock_test_mode: bool = True,
    require_option_messages: bool = False,
    require_trade_update_messages: bool = False,
) -> None:
    """Run a bounded websocket smoke test for stock, option, and trade update streams."""
    config = load_config()
    gateway = AlpacaGateway(config)
    service = StreamSmokeService(gateway)
    result = service.run(
        StreamSmokeConfig(
            underlying=underlying.upper(),
            expiration=date.fromisoformat(expiration) if expiration else None,
            duration_seconds=duration_seconds,
            option_contract_limit=option_contract_limit,
            option_symbols=tuple(
                item.strip().upper() for item in option_symbols.split(",") if item.strip()
            ),
            stock_test_mode=stock_test_mode,
            require_stock_messages=not stock_test_mode,
            require_option_messages=require_option_messages,
            require_trade_update_messages=require_trade_update_messages,
        )
    )
    typer.echo(render_stream_smoke_summary(result))
    typer.echo(render_stream_channel_status(result.stock))
    typer.echo(render_stream_channel_status(result.option))
    typer.echo(render_stream_channel_status(result.trading))
    if not result.passed:
        raise typer.Exit(code=1)


@app.command("live-engine")
def live_engine(
    underlyings: str = "SPY,QQQ,IWM",
    submit_orders: bool = typer.Option(False, "--submit-orders/--preview-orders"),
    daemon: bool = typer.Option(True, "--daemon/--one-shot"),
    start_before_open: bool = typer.Option(
        True,
        "--start-before-open/--market-hours-only",
    ),
    wait_for_candidate_seconds: float = 0.0,
    candidate_poll_seconds: float = 30.0,
    manage_position_seconds: float = 180.0,
    max_runtime_seconds: float | None = None,
    console_events: bool = typer.Option(True, "--console-events/--quiet-console"),
) -> None:
    """Run the live paper-trading engine for the current market session."""
    _configure_live_engine_logging(console_events=console_events)
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = LiveTradingService(
        gateway=AlpacaGateway(config),
        repository=repository,
        risk=config.risk,
        selector_config=_selector_config(config),
    )
    result = service.run(
        LiveTradingConfig(
            underlyings=tuple(_parse_underlyings(underlyings)),
            submit_orders=submit_orders,
            daemon_mode=daemon,
            start_before_open=start_before_open,
            wait_for_candidate_seconds=wait_for_candidate_seconds,
            candidate_poll_seconds=candidate_poll_seconds,
            manage_position_seconds=manage_position_seconds,
            max_runtime_seconds=max_runtime_seconds,
        )
    )
    typer.echo(render_live_trading_summary(result))
    if result.selection is not None:
        entry_time_et = to_market_time(result.selection.candidate.candle.timestamp).isoformat()
        typer.echo(
            f"entry_time_et={entry_time_et} "
            f"stop_price={result.selection.stop_price:.2f} "
            f"score={result.selection.selection_score:.2f}"
        )
        typer.echo(result.selection.candidate.reason)


@app.command("live-report")
def live_report(
    session_id: str = "latest",
    output_dir: str = "logs/reports",
    export: bool = True,
) -> None:
    """Render one live-trading session report from persisted fills and events."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    session = (
        repository.load_latest_live_trade_session(require_fills=True)
        if session_id == "latest"
        else repository.load_live_trade_session(session_id)
    )
    if session is None:
        raise typer.BadParameter(f"No live session found for session_id={session_id}")

    report = build_live_session_report(
        session=session,
        fills=repository.load_live_fills(session.session_id),
        events=repository.load_live_session_events(session.session_id),
    )
    typer.echo(render_live_session_summary(report))
    typer.echo(render_live_trade_report_table(report))
    typer.echo(render_live_trade_step_table(report))
    typer.echo(render_live_session_event_table(report))

    if export:
        base_dir = Path(output_dir)
        markdown_path = export_live_session_report_markdown(
            report,
            base_dir / f"live_session_{session.session_id}.md",
        )
        csv_path = export_live_trade_steps_csv(
            report,
            base_dir / f"live_session_{session.session_id}_events.csv",
        )
        typer.echo(f"markdown={markdown_path}")
        typer.echo(f"csv={csv_path}")


@app.command("live-audit")
def live_audit(session_id: str = "latest") -> None:
    """Compare broker state against persisted live session orders, fills, and events."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    session = (
        repository.load_latest_live_trade_session(require_fills=True)
        if session_id == "latest"
        else repository.load_live_trade_session(session_id)
    )
    if session is None:
        raise typer.BadParameter(f"No live session found for session_id={session_id}")

    fills = repository.load_live_fills(session.session_id)
    events = repository.load_live_session_events(session.session_id)
    orders = repository.load_live_orders(session.session_id)
    report = build_live_session_report(
        session=session,
        fills=fills,
        events=events,
    )
    broker_position = None
    if session.contract_symbol:
        broker_position = AlpacaGateway(config).get_open_position(session.contract_symbol)
    audit = build_live_session_audit(
        session=session,
        report=report,
        orders=orders,
        broker_open_quantity=0 if broker_position is None else int(max(broker_position.qty, 0)),
        broker_avg_entry_price=(
            None if broker_position is None else broker_position.avg_entry_price
        ),
    )
    typer.echo(render_live_session_audit_summary(audit))
    typer.echo(render_live_session_audit_checks(audit))
    typer.echo(render_live_order_table(orders))
    typer.echo(render_live_session_event_table(report))
    if not audit.passed:
        raise typer.Exit(code=1)


@app.command("live-validate-exit")
def live_validate_exit(
    session_id: str = "latest",
    run_engine: bool = typer.Option(False, "--run-engine/--inspect-only"),
    underlyings: str = "SPY,QQQ,IWM",
    wait_for_candidate_seconds: float = 180.0,
    candidate_poll_seconds: float = 5.0,
    manage_position_seconds: float = 0.0,
    entry_fill_timeout_seconds: float = 2.0,
    console_events: bool = typer.Option(True, "--console-events/--quiet-console"),
) -> None:
    """Run or inspect a paper-live session and validate shutdown-close parity."""
    _configure_live_engine_logging(console_events=console_events)
    config = load_config()
    if not config.alpaca.paper:
        typer.echo(
            "live-validate-exit only supports Alpaca paper accounts. "
            "Set alpaca_paper: true before using --run-engine."
        )
        raise typer.Exit(code=2)

    typer.echo(f"paper={config.alpaca.paper} base_url={config.alpaca.base_url}")
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    gateway = AlpacaGateway(config)

    if run_engine:
        service = LiveTradingService(
            gateway=gateway,
            repository=repository,
            risk=config.risk,
            selector_config=_selector_config(config),
        )
        result = service.run(
            LiveTradingConfig(
                underlyings=tuple(_parse_underlyings(underlyings)),
                submit_orders=True,
                daemon_mode=False,
                wait_for_candidate_seconds=wait_for_candidate_seconds,
                candidate_poll_seconds=candidate_poll_seconds,
                manage_position_seconds=manage_position_seconds,
                entry_fill_timeout_seconds=entry_fill_timeout_seconds,
            )
        )
        typer.echo(render_live_trading_summary(result))
        session_id = result.session_id

    session = (
        repository.load_latest_live_trade_session(require_fills=False)
        if session_id == "latest"
        else repository.load_live_trade_session(session_id)
    )
    if session is None:
        raise typer.BadParameter(f"No live session found for session_id={session_id}")

    orders = repository.load_live_orders(session.session_id)
    fills = repository.load_live_fills(session.session_id)
    events = repository.load_live_session_events(session.session_id)
    latest_exit_order = next(
        (order for order in reversed(orders) if order.action == "sell_to_close"),
        None,
    )
    broker_exit_order_status: str | None = None
    if latest_exit_order is not None:
        broker_exit_order_status = gateway.get_order(latest_exit_order.order_id).status
    broker_open_quantity = 0
    if session.contract_symbol:
        broker_position = gateway.get_open_position(session.contract_symbol)
        if broker_position is not None:
            broker_open_quantity = int(max(broker_position.qty, 0))

    validation = build_live_execution_validation_report(
        session=session,
        orders=orders,
        fills=fills,
        events=events,
        broker_open_quantity=broker_open_quantity,
        broker_exit_order_status=broker_exit_order_status,
        require_shutdown_ladder=True,
    )
    report = build_live_session_report(
        session=session,
        fills=fills,
        events=events,
    )
    typer.echo(render_live_session_summary(report))
    typer.echo(render_live_execution_validation_summary(validation))
    typer.echo(render_live_execution_validation_details(validation))
    if orders:
        typer.echo(render_live_order_table(orders))
    typer.echo(render_live_trade_step_table(report))
    typer.echo(render_live_session_event_table(report))

    if broker_open_quantity > 0:
        contract = "-"
        if session.contract_symbol:
            contract = format_option_symbol(session.contract_symbol)
        typer.echo(
            f"required_action: broker still reports open_qty={broker_open_quantity} "
            f"for contract={contract}"
        )

    if not validation.passed:
        raise typer.Exit(code=1)


def _configure_live_engine_logging(*, console_events: bool) -> None:
    """Configure file logging for the live engine and suppress noisy stream logs."""
    log_path = Path("logs/live_engine.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not any(
        isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename) == log_path.resolve()
        for handler in LIVE_ENGINE_LOGGER.handlers
    ):
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        LIVE_ENGINE_LOGGER.addHandler(handler)
    _configure_live_engine_console_logging(enabled=console_events)
    LIVE_ENGINE_LOGGER.setLevel(logging.INFO)
    LIVE_ENGINE_LOGGER.propagate = False

    for logger_name in (
        "alpaca",
        "alpaca.data.live",
        "alpaca.trading.stream",
        "websocket",
        "websockets",
    ):
        logging.getLogger(logger_name).setLevel(logging.CRITICAL)


def _configure_live_engine_console_logging(*, enabled: bool) -> None:
    """Attach or remove the stdout handler for live event streaming."""
    marker = "codex_live_console"
    existing = [
        handler for handler in LIVE_ENGINE_LOGGER.handlers if getattr(handler, "name", "") == marker
    ]
    if not enabled:
        for handler in existing:
            LIVE_ENGINE_LOGGER.removeHandler(handler)
            handler.close()
        return
    if existing:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.name = marker
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    LIVE_ENGINE_LOGGER.addHandler(handler)


@app.command("seed-underlying")
def seed_underlying(symbol: str = "SPY", lookback_days: int = 5) -> None:
    """Seed recent minute bars for one underlying."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    inserted = service.seed_underlying_bars(symbol=symbol, lookback_days=lookback_days)
    typer.echo(f"Seeded {inserted} bars for {symbol}")


@app.command("seed-underlying-range")
def seed_underlying_range(
    underlyings: str = "SPY,QQQ,IWM",
    start_date: str = "2025-09-01",
    end_date: str = "2026-03-18",
) -> None:
    """Seed stored underlying minute bars across a historical session range."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = IngestionService(AlpacaGateway(config), repository)
    for symbol in _parse_underlyings(underlyings):
        inserted = service.seed_underlying_session_range(
            underlying=symbol,
            start_date=date.fromisoformat(start_date),
            end_date=date.fromisoformat(end_date),
        )
        typer.echo(
            f"underlying={symbol} start_date={start_date} end_date={end_date} "
            f"underlying_bars={inserted}"
        )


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
    service = PlanningService(repository, level_config=historical_level_detection_config())
    plan = service._strategy.build_plan(symbol=symbol, candles=_sample_candles(symbol))
    typer.echo(f"{plan.symbol} {plan.market_date}")
    typer.echo(plan.context_notes)
    for bias, scenario in plan.scenarios.items():
        typer.echo(
            f"{bias}: entry={scenario.entry_level:.2f} stop={scenario.stop_level:.2f} "
            f"targets={scenario.exit_levels}"
        )


@app.command("refresh-levels")
def refresh_levels(
    underlyings: str = "SPY,QQQ,IWM",
    session_date: str | None = None,
    lookback_days: int | None = None,
) -> None:
    """Rebuild and persist the stored historical level book for one session date."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = PlanningService(repository, level_config=historical_level_detection_config())
    target_lookback_days = _resolve_lookback_days(config, lookback_days)
    target_session_date = (
        date.fromisoformat(session_date) if session_date else current_market_date()
    )
    for symbol in _parse_underlyings(underlyings):
        levels = service.refresh_historical_levels(
            symbol=symbol,
            session_date=target_session_date,
            lookback_days=target_lookback_days,
        )
        typer.echo(
            f"symbol={symbol} session_date={target_session_date.isoformat()} "
            f"lookback_days={target_lookback_days} stored_levels={len(levels)}"
        )


@app.command("historical-levels")
def historical_levels(
    underlyings: str = "all",
    session_date: str | None = None,
) -> None:
    """Display the latest stored historical levels for all or selected symbols."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    target_date = date.fromisoformat(session_date) if session_date else current_market_date()
    symbols = (
        None if underlyings.strip().lower() == "all" else tuple(_parse_underlyings(underlyings))
    )
    snapshots = repository.load_historical_level_snapshots(
        symbols=symbols,
        as_of_date=target_date,
    )
    if not snapshots:
        symbol_detail = underlyings if symbols is not None else "all symbols"
        raise typer.BadParameter(
            "No historical levels found for "
            f"{symbol_detail} at or before {target_date.isoformat()}."
        )

    for index, snapshot in enumerate(snapshots):
        if index:
            typer.echo()
        typer.echo(render_historical_level_snapshot_summary(snapshot))
        typer.echo(render_historical_level_snapshot_table(snapshot))


@app.command("plan-day")
def plan_day(
    underlyings: str = "SPY,QQQ,IWM",
    session_date: str | None = None,
    refresh_levels: bool = True,
    lookback_days: int | None = None,
    output_dir: str = "logs/plans",
) -> None:
    """Build, persist, and display the daily trade plan from stored data."""
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = PlanningService(repository, level_config=historical_level_detection_config())
    plan_date = date.fromisoformat(session_date) if session_date else current_market_date()
    base_output_dir = Path(output_dir)
    target_lookback_days = _resolve_lookback_days(config, lookback_days)

    for symbol in _parse_underlyings(underlyings):
        result = service.build_and_store(
            symbol=symbol,
            session_date=plan_date,
            refresh_levels=refresh_levels,
            lookback_days=target_lookback_days,
        )
        artifact_path = export_trade_plan_markdown(
            result.plan,
            base_output_dir / f"{symbol.lower()}_trade_plan_{plan_date.isoformat()}.md",
        )
        typer.echo(render_trade_plan_summary(result.plan))
        typer.echo(result.plan.context_notes)
        typer.echo(render_trade_plan_scenarios(result.plan))
        typer.echo(render_trade_plan_levels(result.plan))
        typer.echo(
            f"stored_level_count={result.stored_level_count} "
            f"in_play_level_count={result.in_play_level_count} markdown={artifact_path}"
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
        historical_lookback_days=config.historical_level_lookback_days,
        level_config=historical_level_detection_config(),
    )
    result = service.run_session(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
    )
    typer.echo(
        f"session={result.session_date} bias={result.bias} "
        f"contract={format_option_symbol(result.contract_symbol)} "
        f"entry_time_et={to_market_time(result.entry_time_utc).isoformat()} "
        f"exit_time_et={to_market_time(result.exit_time_utc).isoformat()} "
        f"entry_price={result.entry_price:.2f}"
    )
    typer.echo(format_option_text(result.reason))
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
        historical_lookback_days=config.historical_level_lookback_days,
        level_config=historical_level_detection_config(),
    )
    result = service.run_session(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
    )
    typer.echo(
        f"session={result.session_date} bias={result.bias} "
        f"contract={format_option_symbol(result.contract_symbol)} "
        f"entry_time_et={to_market_time(result.entry_time_utc).isoformat()} "
        f"exit_time_et={to_market_time(result.exit_time_utc).isoformat()} "
        f"entry_price={result.entry_price:.2f}"
    )
    typer.echo(format_option_text(result.reason))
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
        historical_lookback_days=config.historical_level_lookback_days,
        level_config=historical_level_detection_config(),
    )
    result = service.run_multi_trade_session(
        underlying=underlying,
        session_date=date.fromisoformat(session_date),
    )
    typer.echo(render_daily_backtest_summary(result))
    for trade in result.trades:
        typer.echo(
            f"{trade.bias} contract={format_option_symbol(trade.contract_symbol)} "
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
        historical_lookback_days=config.historical_level_lookback_days,
        level_config=historical_level_detection_config(),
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
        selector_config=_selector_config(config),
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


@app.command("portfolio-report-day")
def portfolio_report_day(
    underlyings: str = "SPY,QQQ,IWM",
    session_date: str | None = None,
) -> None:
    """Generate a one-day portfolio report from the ranked selector."""
    report_date = session_date or current_market_date().isoformat()
    _render_portfolio_report(
        underlyings=underlyings,
        start_date=report_date,
        end_date=report_date,
    )


@app.command("portfolio-report-range")
def portfolio_report_range(
    underlyings: str = "SPY,QQQ,IWM",
    start_date: str = "2026-01-02",
    end_date: str = "2026-03-18",
) -> None:
    """Generate a per-day portfolio report table across a date range."""
    _render_portfolio_report(
        underlyings=underlyings,
        start_date=start_date,
        end_date=end_date,
    )


@app.command("portfolio-export-range")
def portfolio_export_range(
    underlyings: str = "SPY,QQQ,IWM",
    start_date: str = "2026-01-02",
    end_date: str = "2026-03-18",
    output_dir: str = "logs/reports",
) -> None:
    """Generate, persist, and export portfolio reports as CSV and Markdown."""
    reports = _build_and_store_portfolio_reports(
        underlyings=underlyings,
        start_date=start_date,
        end_date=end_date,
    )
    weekly = build_portfolio_period_reports(reports, period="week")
    monthly = build_portfolio_period_reports(reports, period="month")
    base_dir = Path(output_dir)
    slug = f"{start_date}_{end_date}"
    csv_path = export_portfolio_day_reports_csv(reports, base_dir / f"portfolio_daily_{slug}.csv")
    markdown_path = export_portfolio_report_markdown(
        reports,
        weekly=weekly,
        monthly=monthly,
        path=base_dir / f"portfolio_report_{slug}.md",
        title=f"Portfolio Report {start_date} to {end_date}",
    )
    typer.echo(f"csv={csv_path}")
    typer.echo(f"markdown={markdown_path}")
    typer.echo(render_portfolio_period_report_table(monthly))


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


def _resolve_lookback_days(config: AppConfig, override: int | None) -> int:
    if override is not None:
        return override
    return config.historical_level_lookback_days


def _selector_config(config: AppConfig) -> PortfolioSelectorConfig:
    return PortfolioSelectorConfig(
        historical_lookback_days=config.historical_level_lookback_days,
        level_detection=historical_level_detection_config(),
    )


def _render_portfolio_report(
    *,
    underlyings: str,
    start_date: str,
    end_date: str,
) -> None:
    reports = _build_and_store_portfolio_reports(
        underlyings=underlyings,
        start_date=start_date,
        end_date=end_date,
    )
    weekly = build_portfolio_period_reports(reports, period="week")
    monthly = build_portfolio_period_reports(reports, period="month")
    realized_pnl = round(sum(item.pnl_dollars for item in reports), 2)
    positive_days = sum(1 for item in reports if item.pnl_dollars > 0)
    negative_days = sum(1 for item in reports if item.pnl_dollars < 0)
    flat_days = sum(1 for item in reports if item.pnl_dollars == 0)
    typer.echo(
        f"days={len(reports)}, positive_days={positive_days}, negative_days={negative_days}, "
        f"flat_days={flat_days}, realized_pnl=${realized_pnl:.2f}"
    )
    typer.echo(render_portfolio_day_report_table(reports))
    typer.echo(render_portfolio_period_report_table(weekly))
    typer.echo(render_portfolio_period_report_table(monthly))


def _build_and_store_portfolio_reports(
    *,
    underlyings: str,
    start_date: str,
    end_date: str,
) -> list:
    config = load_config()
    gateway = AlpacaGateway(config)
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    service = StoredPortfolioBacktestService(
        repository=repository,
        risk=config.risk,
        selector_config=_selector_config(config),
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
    reports = build_portfolio_day_reports(results)
    repository.save_portfolio_day_reports(reports)
    return reports


def _is_missing_session_error(error: ValueError) -> bool:
    message = str(error)
    return (
        "No underlying bars returned" in message or "No stored replay candidates found" in message
    )
