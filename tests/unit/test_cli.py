from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

import codex_trader.cli.main as cli_main


def test_refresh_levels_cli_passes_lookback_days(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, str, int]] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def refresh_historical_levels(
            self,
            *,
            symbol: str,
            session_date,
            lookback_days: int,
        ) -> list[object]:
            calls.append((symbol, session_date.isoformat(), lookback_days))
            return [object(), object()]

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(storage=SimpleNamespace(database_path=tmp_path / "trading.db")),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: object())
    monkeypatch.setattr(cli_main, "PlanningService", FakePlanningService)

    result = CliRunner().invoke(
        cli_main.app,
        [
            "refresh-levels",
            "--underlyings",
            "SPY,QQQ",
            "--session-date",
            "2026-03-19",
            "--lookback-days",
            "365",
        ],
    )

    assert result.exit_code == 0
    assert calls == [("SPY", "2026-03-19", 365), ("QQQ", "2026-03-19", 365)]
    assert "lookback_days=365" in result.stdout


def test_refresh_levels_cli_uses_config_lookback_by_default(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[int] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def refresh_historical_levels(
            self,
            *,
            symbol: str,
            session_date,
            lookback_days: int,
        ) -> list[object]:
            calls.append(lookback_days)
            return [object()]

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(
            storage=SimpleNamespace(database_path=tmp_path / "trading.db"),
            historical_level_lookback_days=365,
        ),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: object())
    monkeypatch.setattr(cli_main, "PlanningService", FakePlanningService)

    result = CliRunner().invoke(
        cli_main.app,
        ["refresh-levels", "--underlyings", "SPY", "--session-date", "2026-03-19"],
    )

    assert result.exit_code == 0
    assert calls == [365]
    assert "lookback_days=365" in result.stdout


def test_plan_day_cli_passes_lookback_days(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, str, bool, int]] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def build_and_store(
            self,
            *,
            symbol: str,
            session_date,
            refresh_levels: bool,
            lookback_days: int,
        ) -> SimpleNamespace:
            calls.append((symbol, session_date.isoformat(), refresh_levels, lookback_days))
            return SimpleNamespace(
                plan=SimpleNamespace(context_notes="context"),
                stored_level_count=12,
                in_play_level_count=4,
            )

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(storage=SimpleNamespace(database_path=tmp_path / "trading.db")),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: object())
    monkeypatch.setattr(cli_main, "PlanningService", FakePlanningService)
    monkeypatch.setattr(cli_main, "export_trade_plan_markdown", lambda plan, path: path)
    monkeypatch.setattr(cli_main, "render_trade_plan_summary", lambda plan: "summary")
    monkeypatch.setattr(cli_main, "render_trade_plan_scenarios", lambda plan: "scenarios")
    monkeypatch.setattr(cli_main, "render_trade_plan_levels", lambda plan: "levels")

    result = CliRunner().invoke(
        cli_main.app,
        [
            "plan-day",
            "--underlyings",
            "SPY",
            "--session-date",
            "2026-03-19",
            "--refresh-levels",
            "--lookback-days",
            "365",
            "--output-dir",
            str(tmp_path / "plans"),
        ],
    )

    assert result.exit_code == 0
    assert calls == [("SPY", "2026-03-19", True, 365)]
    assert "stored_level_count=12" in result.stdout


def test_plan_day_cli_uses_config_lookback_by_default(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[int] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def build_and_store(
            self,
            *,
            symbol: str,
            session_date,
            refresh_levels: bool,
            lookback_days: int,
        ) -> SimpleNamespace:
            calls.append(lookback_days)
            return SimpleNamespace(
                plan=SimpleNamespace(context_notes="context"),
                stored_level_count=12,
                in_play_level_count=4,
            )

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(
            storage=SimpleNamespace(database_path=tmp_path / "trading.db"),
            historical_level_lookback_days=365,
        ),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: object())
    monkeypatch.setattr(cli_main, "PlanningService", FakePlanningService)
    monkeypatch.setattr(cli_main, "export_trade_plan_markdown", lambda plan, path: path)
    monkeypatch.setattr(cli_main, "render_trade_plan_summary", lambda plan: "summary")
    monkeypatch.setattr(cli_main, "render_trade_plan_scenarios", lambda plan: "scenarios")
    monkeypatch.setattr(cli_main, "render_trade_plan_levels", lambda plan: "levels")

    result = CliRunner().invoke(
        cli_main.app,
        [
            "plan-day",
            "--underlyings",
            "SPY",
            "--session-date",
            "2026-03-19",
            "--output-dir",
            str(tmp_path / "plans"),
        ],
    )

    assert result.exit_code == 0
    assert calls == [365]


def test_refresh_levels_cli_defaults_session_date_to_current_et(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def refresh_historical_levels(
            self,
            *,
            symbol: str,
            session_date,
            lookback_days: int,
        ) -> list[object]:
            calls.append(session_date.isoformat())
            return [object()]

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(
            storage=SimpleNamespace(database_path=tmp_path / "trading.db"),
            historical_level_lookback_days=365,
        ),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: object())
    monkeypatch.setattr(cli_main, "PlanningService", FakePlanningService)
    monkeypatch.setattr(cli_main, "current_market_date", lambda: date(2026, 3, 20))

    result = CliRunner().invoke(cli_main.app, ["refresh-levels", "--underlyings", "SPY"])

    assert result.exit_code == 0
    assert calls == ["2026-03-20"]
    assert "session_date=2026-03-20" in result.stdout


def test_plan_day_cli_defaults_session_date_to_current_et(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config=None) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def build_and_store(
            self,
            *,
            symbol: str,
            session_date,
            refresh_levels: bool,
            lookback_days: int,
        ) -> SimpleNamespace:
            calls.append(session_date.isoformat())
            return SimpleNamespace(
                plan=SimpleNamespace(context_notes="context"),
                stored_level_count=12,
                in_play_level_count=4,
            )

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(
            storage=SimpleNamespace(database_path=tmp_path / "trading.db"),
            historical_level_lookback_days=365,
        ),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: object())
    monkeypatch.setattr(cli_main, "PlanningService", FakePlanningService)
    monkeypatch.setattr(cli_main, "current_market_date", lambda: date(2026, 3, 20))
    monkeypatch.setattr(cli_main, "export_trade_plan_markdown", lambda plan, path: path)
    monkeypatch.setattr(cli_main, "render_trade_plan_summary", lambda plan: "summary")
    monkeypatch.setattr(cli_main, "render_trade_plan_scenarios", lambda plan: "scenarios")
    monkeypatch.setattr(cli_main, "render_trade_plan_levels", lambda plan: "levels")

    result = CliRunner().invoke(
        cli_main.app,
        ["plan-day", "--underlyings", "SPY", "--output-dir", str(tmp_path / "plans")],
    )

    assert result.exit_code == 0
    assert calls == ["2026-03-20"]
    assert "spy_trade_plan_2026-03-20.md" in result.stdout


def test_historical_levels_cli_renders_selected_snapshots(
    monkeypatch,
    tmp_path: Path,
) -> None:
    snapshot = SimpleNamespace(symbol="SPY")

    class FakeRepository:
        def load_historical_level_snapshots(self, *, symbols, as_of_date):  # noqa: ANN001
            assert symbols == ("SPY",)
            assert as_of_date == date(2026, 3, 19)
            return [snapshot]

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(storage=SimpleNamespace(database_path=tmp_path / "trading.db")),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: FakeRepository())
    monkeypatch.setattr(
        cli_main,
        "render_historical_level_snapshot_summary",
        lambda item: f"summary:{item.symbol}",
    )
    monkeypatch.setattr(
        cli_main,
        "render_historical_level_snapshot_table",
        lambda item: f"table:{item.symbol}",
    )

    result = CliRunner().invoke(
        cli_main.app,
        ["historical-levels", "--underlyings", "SPY", "--session-date", "2026-03-19"],
    )

    assert result.exit_code == 0
    assert "summary:SPY" in result.stdout
    assert "table:SPY" in result.stdout


def test_live_report_cli_uses_latest_session_with_fills(
    monkeypatch,
    tmp_path: Path,
) -> None:
    session = SimpleNamespace(session_id="filled-session")
    calls: list[bool] = []

    class FakeRepository:
        def load_latest_live_trade_session(self, require_fills: bool = False):  # noqa: ANN001
            calls.append(require_fills)
            return session

        def load_live_trade_session(self, session_id: str):  # pragma: no cover
            raise AssertionError(session_id)

        def load_live_fills(self, session_id: str) -> list[object]:
            assert session_id == "filled-session"
            return []

        def load_live_session_events(self, session_id: str) -> list[object]:
            assert session_id == "filled-session"
            return []

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(storage=SimpleNamespace(database_path=tmp_path / "trading.db")),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: FakeRepository())
    monkeypatch.setattr(cli_main, "build_live_session_report", lambda **_: SimpleNamespace())
    monkeypatch.setattr(cli_main, "render_live_session_summary", lambda report: "summary")
    monkeypatch.setattr(cli_main, "render_live_trade_report_table", lambda report: "trades")
    monkeypatch.setattr(cli_main, "render_live_trade_step_table", lambda report: "steps")
    monkeypatch.setattr(cli_main, "render_live_session_event_table", lambda report: "events")

    result = CliRunner().invoke(cli_main.app, ["live-report", "--no-export"])

    assert result.exit_code == 0
    assert calls == [True]
    assert "summary" in result.stdout


def test_live_audit_cli_fails_when_broker_and_db_diverge(
    monkeypatch,
    tmp_path: Path,
) -> None:
    session = SimpleNamespace(session_id="filled-session", contract_symbol="SPY260320P00650000")
    report = SimpleNamespace()
    audit = SimpleNamespace(passed=False)

    class FakeRepository:
        def load_latest_live_trade_session(self, require_fills: bool = False):  # noqa: ANN001
            assert require_fills is True
            return session

        def load_live_trade_session(self, session_id: str):  # pragma: no cover
            raise AssertionError(session_id)

        def load_live_fills(self, session_id: str) -> list[object]:
            assert session_id == "filled-session"
            return []

        def load_live_orders(self, session_id: str) -> list[object]:
            assert session_id == "filled-session"
            return []

        def load_live_session_events(self, session_id: str) -> list[object]:
            assert session_id == "filled-session"
            return []

    class FakeGateway:
        def get_open_position(self, symbol: str):  # noqa: ANN001
            return SimpleNamespace(qty=1.0, qty_available=0.0, avg_entry_price=1.03)

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(storage=SimpleNamespace(database_path=tmp_path / "trading.db")),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: FakeRepository())
    monkeypatch.setattr(cli_main, "AlpacaGateway", lambda config: FakeGateway())
    monkeypatch.setattr(cli_main, "build_live_session_report", lambda **_: report)
    monkeypatch.setattr(cli_main, "build_live_session_audit", lambda **_: audit)
    monkeypatch.setattr(cli_main, "render_live_session_audit_summary", lambda _: "audit")
    monkeypatch.setattr(cli_main, "render_live_session_audit_checks", lambda _: "checks")
    monkeypatch.setattr(cli_main, "render_live_order_table", lambda _: "orders")
    monkeypatch.setattr(cli_main, "render_live_session_event_table", lambda _: "events")

    result = CliRunner().invoke(cli_main.app, ["live-audit"])

    assert result.exit_code == 1
    assert "audit" in result.stdout
    assert "checks" in result.stdout


def test_portfolio_report_day_cli_defaults_to_current_et(
    monkeypatch,
) -> None:
    calls: list[tuple[str, str, str]] = []

    monkeypatch.setattr(cli_main, "current_market_date", lambda: date(2026, 3, 20))
    monkeypatch.setattr(
        cli_main,
        "_render_portfolio_report",
        lambda *, underlyings, start_date, end_date: calls.append(
            (underlyings, start_date, end_date)
        ),
    )

    result = CliRunner().invoke(cli_main.app, ["portfolio-report-day"])

    assert result.exit_code == 0
    assert calls == [("SPY,QQQ,IWM", "2026-03-20", "2026-03-20")]


def test_live_validate_exit_cli_requires_paper_account(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(
            alpaca=SimpleNamespace(paper=False, base_url="https://api.alpaca.markets"),
            storage=SimpleNamespace(database_path=tmp_path / "trading.db"),
        ),
    )

    result = CliRunner().invoke(cli_main.app, ["live-validate-exit"])

    assert result.exit_code != 0
    assert "only supports Alpaca paper accounts" in result.stdout


def test_live_validate_exit_cli_runs_engine_and_renders_validation(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[tuple[str, ...], float]] = []

    class FakeRepository:
        def load_live_trade_session(self, session_id: str):  # noqa: ANN001
            assert session_id == "run-session"
            return SimpleNamespace(
                session_id="run-session",
                status="completed",
                contract_symbol="SPY260320P00650000",
            )

        def load_latest_live_trade_session(self, require_fills: bool = False):  # noqa: ANN001
            raise AssertionError(require_fills)

        def load_live_orders(self, session_id: str) -> list[object]:
            assert session_id == "run-session"
            return [SimpleNamespace(order_id="exit-1", action="sell_to_close", status="filled")]

        def load_live_fills(self, session_id: str) -> list[object]:
            assert session_id == "run-session"
            return []

        def load_live_session_events(self, session_id: str) -> list[object]:
            assert session_id == "run-session"
            return []

    class FakeGateway:
        def get_order(self, order_id: str):  # noqa: ANN001
            assert order_id == "exit-1"
            return SimpleNamespace(status="filled")

        def get_open_position(self, symbol: str):  # noqa: ANN001
            assert symbol == "SPY260320P00650000"
            return None

    class FakeService:
        def __init__(self, **kwargs) -> None:  # noqa: ANN003
            self.kwargs = kwargs

        def run(self, config):  # noqa: ANN001
            calls.append((config.underlyings, config.candidate_poll_seconds))
            return SimpleNamespace(
                session_id="run-session",
                status="completed",
                detail="shutdown close",
                realized_pnl=0.0,
                trades_completed=1,
                previews_seen=0,
                entry_order_id="entry-1",
                exit_order_ids=("exit-1",),
                selection=None,
            )

    monkeypatch.setattr(
        cli_main,
        "load_config",
        lambda: SimpleNamespace(
            alpaca=SimpleNamespace(paper=True, base_url="https://paper-api.alpaca.markets"),
            storage=SimpleNamespace(database_path=tmp_path / "trading.db"),
            risk=SimpleNamespace(),
            historical_level_lookback_days=365,
        ),
    )
    monkeypatch.setattr(cli_main, "initialize_database", lambda path: None)
    monkeypatch.setattr(cli_main, "TradingRepository", lambda path: FakeRepository())
    monkeypatch.setattr(cli_main, "AlpacaGateway", lambda config: FakeGateway())
    monkeypatch.setattr(cli_main, "LiveTradingService", lambda **kwargs: FakeService(**kwargs))
    monkeypatch.setattr(cli_main, "_selector_config", lambda config: SimpleNamespace())
    monkeypatch.setattr(cli_main, "render_live_trading_summary", lambda result: "live-summary")
    monkeypatch.setattr(
        cli_main,
        "build_live_execution_validation_report",
        lambda **kwargs: SimpleNamespace(passed=True),
    )
    monkeypatch.setattr(
        cli_main,
        "render_live_execution_validation_summary",
        lambda report: "validation-summary",
    )
    monkeypatch.setattr(
        cli_main,
        "render_live_execution_validation_details",
        lambda report: "validation-details",
    )
    monkeypatch.setattr(cli_main, "build_live_session_report", lambda **kwargs: SimpleNamespace())
    monkeypatch.setattr(cli_main, "render_live_session_summary", lambda report: "session-summary")
    monkeypatch.setattr(cli_main, "render_live_order_table", lambda orders: "orders-table")
    monkeypatch.setattr(cli_main, "render_live_trade_step_table", lambda report: "trade-steps")
    monkeypatch.setattr(cli_main, "render_live_session_event_table", lambda report: "events-table")

    result = CliRunner().invoke(
        cli_main.app,
        ["live-validate-exit", "--run-engine", "--underlyings", "SPY,QQQ"],
    )

    assert result.exit_code == 0
    assert calls == [(("SPY", "QQQ"), 5.0)]
    assert "paper=True" in result.stdout
    assert "live-summary" in result.stdout
    assert "session-summary" in result.stdout
    assert "validation-summary" in result.stdout
    assert "orders-table" in result.stdout
    assert "trade-steps" in result.stdout
    assert "events-table" in result.stdout
