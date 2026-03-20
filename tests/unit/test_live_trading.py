from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import time_machine

import codex_trader.services.live_trading as live_trading_module
from codex_trader.adapters.alpaca.client import (
    AlpacaMarketClock,
    AlpacaOrderPreview,
    AlpacaOrderStatus,
    AlpacaPositionStatus,
)
from codex_trader.config.settings import RiskConfig, historical_level_detection_config
from codex_trader.domain.models import Bias, Candle, OptionContract, OptionQuote, OptionRight
from codex_trader.services.live_trading import LiveSelection, LiveTradingConfig, LiveTradingService
from codex_trader.services.portfolio_backtest import (
    SETUPS,
    PortfolioCandidate,
    PortfolioSelectorConfig,
)
from codex_trader.storage.database import connect, initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import DetectedLevel, LevelKind
from codex_trader.utils.time import to_market_time


@dataclass
class FakeQuoteMessage:
    symbol: str
    timestamp: datetime
    bid_price: float
    ask_price: float
    bid_size: int = 1
    ask_size: int = 1


class FakeTradingStream:
    def __init__(self, message: object | None = None, gateway: FakeGateway | None = None) -> None:
        self._message = message
        self._gateway = gateway

    def subscribe_trade_updates(self, handler) -> None:  # noqa: ANN001
        self.handler = handler

    def run(self) -> None:
        if self._message is not None:
            if self._gateway is not None:
                self._gateway.trade_update_emitted = True
            asyncio.run(self.handler(self._message))
        return None

    async def stop_ws(self) -> None:
        return None


class FakeOptionStream:
    def __init__(self, quote: FakeQuoteMessage) -> None:
        self._quote = quote
        self._handler = None

    def subscribe_quotes(self, handler, *symbols: str) -> None:  # noqa: ANN001
        self._handler = handler

    def run(self) -> None:
        if self._handler is not None:
            asyncio.run(self._handler(self._quote))

    async def stop_ws(self) -> None:
        return None


class FakeGateway:
    def __init__(
        self,
        *,
        with_candidate: bool,
        market_clock: AlpacaMarketClock | None = None,
    ) -> None:
        session_date = to_market_time(datetime.now(tz=UTC)).date()
        session_start = datetime.combine(session_date, datetime.min.time(), tzinfo=UTC) + timedelta(
            hours=13, minutes=30
        )
        self._stock_bars = _build_candidate_bars(session_start) if with_candidate else []
        self._contract = OptionContract(
            symbol=f"QQQ{session_date.strftime('%y%m%d')}P00601000",
            underlying="QQQ",
            expiration=session_date.isoformat(),
            strike=601.0,
            right=OptionRight.PUT,
        )
        self._quote = OptionQuote(
            symbol=self._contract.symbol,
            timestamp=session_start + timedelta(minutes=60),
            bid_price=1.38,
            ask_price=1.42,
        )
        self.submitted_orders: list[tuple[str, int, float, str, bool]] = []
        self.replaced_orders: list[tuple[str, int, float]] = []
        self.trade_update_emitted = False
        timestamp = datetime.now(tz=UTC)
        self._market_clock = market_clock or AlpacaMarketClock(
            timestamp=timestamp,
            is_open=True,
            next_open=timestamp,
            next_close=timestamp + timedelta(hours=6),
        )

    def get_market_clock(self) -> AlpacaMarketClock:
        if not self._market_clock.is_open and datetime.now(tz=UTC) >= self._market_clock.next_open:
            return AlpacaMarketClock(
                timestamp=datetime.now(tz=UTC),
                is_open=True,
                next_open=self._market_clock.next_open,
                next_close=self._market_clock.next_close,
            )
        return self._market_clock

    def fetch_stock_bars(self, symbol: str, start: datetime, end: datetime) -> list[Candle]:
        return self._stock_bars if symbol == "QQQ" else []

    def fetch_option_chain(
        self,
        underlying: str,
        expiration,
        option_right: OptionRight | None = None,  # noqa: ANN001
    ) -> list[tuple[OptionContract, OptionQuote | None, float | None]]:
        if not self._stock_bars or underlying != "QQQ":
            return []
        return [(self._contract, self._quote, None)]

    def submit_limit_order(
        self,
        symbol: str,
        quantity: int,
        limit_price: float,
        action: str,
        dry_run: bool = True,
    ) -> AlpacaOrderPreview:
        self.submitted_orders.append((symbol, quantity, limit_price, action, dry_run))
        order_id = "dry-run" if dry_run else f"order-{len(self.submitted_orders)}"
        status = "preview" if dry_run else "accepted"
        return AlpacaOrderPreview(
            id=order_id,
            symbol=symbol,
            qty=float(quantity),
            side="buy" if action == "buy_to_open" else "sell",
            limit_price=limit_price,
            status=status,
        )

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        action = "buy" if order_id == "order-1" else "sell"
        filled_price = 1.4 if order_id != "order-1" else 1.1
        timestamp = datetime.now(tz=UTC)
        status = "filled"
        filled_qty = 2.0 if order_id == "order-1" else 1.0
        if order_id == "order-1" and not self.trade_update_emitted:
            status = "accepted"
            filled_qty = 0.0
        return AlpacaOrderStatus(
            id=order_id,
            symbol=self._contract.symbol,
            qty=2.0 if order_id == "order-1" else 1.0,
            filled_qty=filled_qty,
            side=action,
            limit_price=filled_price,
            status=status,
            filled_avg_price=filled_price,
            submitted_at=timestamp,
            filled_at=timestamp,
        )

    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        if symbol != self._contract.symbol:
            return None
        open_quantity = 0.0
        for index, (submitted_symbol, _, _, action, dry_run) in enumerate(
            self.submitted_orders,
            start=1,
        ):
            if dry_run or submitted_symbol != symbol:
                continue
            order = self.get_order(f"order-{index}")
            if action == "buy_to_open":
                open_quantity += order.filled_qty
            elif action == "sell_to_close":
                open_quantity -= order.filled_qty
        if open_quantity <= 0:
            return None
        return AlpacaPositionStatus(
            symbol=symbol,
            qty=float(open_quantity),
            qty_available=float(open_quantity),
            side="long",
            avg_entry_price=1.1,
        )

    def cancel_order(self, order_id: str) -> None:
        return None

    def replace_order(
        self,
        order_id: str,
        *,
        quantity: int,
        limit_price: float,
    ) -> AlpacaOrderPreview:
        self.replaced_orders.append((order_id, quantity, limit_price))
        replacement_id = f"order-{len(self.submitted_orders) + 1}"
        self.submitted_orders.append(
            (self._contract.symbol, quantity, limit_price, "sell_to_close", False)
        )
        return AlpacaOrderPreview(
            id=replacement_id,
            symbol=self._contract.symbol,
            qty=float(quantity),
            side="sell",
            limit_price=limit_price,
            status="accepted",
        )

    def create_option_stream(self) -> FakeOptionStream:
        return FakeOptionStream(
            FakeQuoteMessage(
                symbol=self._contract.symbol,
                timestamp=datetime.now(tz=UTC),
                bid_price=1.4,
                ask_price=1.44,
            )
        )

    def create_trading_stream(self) -> FakeTradingStream:
        message = type(
            "TradeUpdateMessage",
            (),
            {
                "event": "fill",
                "qty": 2,
                "price": 1.1,
                "timestamp": datetime.now(tz=UTC),
                "order": type(
                    "OrderPayload",
                    (),
                    {
                        "id": "order-1",
                        "symbol": self._contract.symbol,
                        "status": "filled",
                        "filled_qty": 2,
                        "filled_avg_price": 1.1,
                    },
                )(),
            },
        )()
        return FakeTradingStream(message=message, gateway=self)


class UnavailableExitGateway(FakeGateway):
    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        return None


class NoFillGateway(FakeGateway):
    def create_trading_stream(self) -> FakeTradingStream:
        return FakeTradingStream(message=None, gateway=self)

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id == "order-1":
            timestamp = datetime.now(tz=UTC)
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=2.0,
                filled_qty=0.0,
                side="buy",
                limit_price=1.1,
                status="accepted",
                filled_avg_price=None,
                submitted_at=timestamp,
                filled_at=None,
            )
        return super().get_order(order_id)


class PartialFillGateway(FakeGateway):
    def __init__(self, *, with_candidate: bool) -> None:
        super().__init__(with_candidate=with_candidate)
        self._entry_canceled = False

    def create_trading_stream(self) -> FakeTradingStream:
        message = type(
            "TradeUpdateMessage",
            (),
            {
                "event": "partial_fill",
                "qty": 1,
                "price": 1.1,
                "timestamp": datetime.now(tz=UTC),
                "order": type(
                    "OrderPayload",
                    (),
                    {
                        "id": "order-1",
                        "symbol": self._contract.symbol,
                        "status": "partially_filled",
                        "filled_qty": 1,
                        "filled_avg_price": 1.1,
                    },
                )(),
            },
        )()
        return FakeTradingStream(message=message, gateway=self)

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id == "order-1":
            timestamp = datetime.now(tz=UTC)
            if not self.trade_update_emitted:
                return AlpacaOrderStatus(
                    id=order_id,
                    symbol=self._contract.symbol,
                    qty=2.0,
                    filled_qty=0.0,
                    side="buy",
                    limit_price=1.1,
                    status="accepted",
                    filled_avg_price=None,
                    submitted_at=timestamp,
                    filled_at=None,
                )
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=2.0,
                filled_qty=1.0,
                side="buy",
                limit_price=1.1,
                status="canceled" if self._entry_canceled else "partially_filled",
                filled_avg_price=1.1,
                submitted_at=timestamp,
                filled_at=timestamp,
            )
        return super().get_order(order_id)

    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        if symbol != self._contract.symbol or not self.trade_update_emitted:
            return None
        open_quantity = 1
        for submitted_symbol, quantity, _, action, dry_run in self.submitted_orders:
            if dry_run or submitted_symbol != symbol:
                continue
            if action == "sell_to_close":
                open_quantity -= quantity
        if open_quantity <= 0:
            return None
        return AlpacaPositionStatus(
            symbol=symbol,
            qty=float(open_quantity),
            qty_available=float(open_quantity),
            side="long",
            avg_entry_price=1.1,
        )

    def cancel_order(self, order_id: str) -> None:
        if order_id == "order-1":
            self._entry_canceled = True


class ReducedExitGateway(FakeGateway):
    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        position = super().get_open_position(symbol)
        if position is None:
            return None
        return AlpacaPositionStatus(
            symbol=position.symbol,
            qty=position.qty,
            qty_available=min(position.qty_available, 1.0),
            side=position.side,
            avg_entry_price=position.avg_entry_price,
        )


class ShutdownReplaceGateway(FakeGateway):
    def __init__(self, *, with_candidate: bool) -> None:
        super().__init__(with_candidate=with_candidate)
        self._shutdown_filled = False

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id == "order-1":
            return super().get_order(order_id)
        timestamp = datetime.now(tz=UTC)
        if order_id == "order-2":
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=2.0,
                filled_qty=0.0,
                side="sell",
                limit_price=1.3,
                status="new",
                filled_avg_price=None,
                submitted_at=timestamp,
                filled_at=None,
            )
        if order_id == "order-3":
            self._shutdown_filled = True
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=2.0,
                filled_qty=2.0,
                side="sell",
                limit_price=1.2,
                status="filled",
                filled_avg_price=1.2,
                submitted_at=timestamp,
                filled_at=timestamp,
            )
        return super().get_order(order_id)

    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        if symbol != self._contract.symbol:
            return None
        if self._shutdown_filled:
            return None
        return AlpacaPositionStatus(
            symbol=symbol,
            qty=2.0,
            qty_available=2.0,
            side="long",
            avg_entry_price=1.1,
        )

    def create_option_stream(self) -> FakeOptionStream:
        return FakeOptionStream(
            FakeQuoteMessage(
                symbol=self._contract.symbol,
                timestamp=datetime.now(tz=UTC) + timedelta(seconds=10),
                bid_price=1.2,
                ask_price=1.6,
            )
        )


class ResidualShutdownGateway(ShutdownReplaceGateway):
    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id in {"order-2", "order-3"}:
            timestamp = datetime.now(tz=UTC)
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=2.0,
                filled_qty=0.0,
                side="sell",
                limit_price=1.2,
                status="new",
                filled_avg_price=None,
                submitted_at=timestamp,
                filled_at=None,
            )
        return super().get_order(order_id)


class LateShutdownFillGateway(FakeGateway):
    def __init__(self, *, with_candidate: bool) -> None:
        super().__init__(with_candidate=with_candidate)
        self._broker_reports_flat = False

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id == "order-1":
            return super().get_order(order_id)
        timestamp = datetime.now(tz=UTC)
        if not self._broker_reports_flat:
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=2.0,
                filled_qty=0.0,
                side="sell",
                limit_price=1.11,
                status="new",
                filled_avg_price=None,
                submitted_at=timestamp,
                filled_at=None,
            )
        return AlpacaOrderStatus(
            id=order_id,
            symbol=self._contract.symbol,
            qty=2.0,
            filled_qty=2.0,
            side="sell",
            limit_price=1.11,
            status="filled",
            filled_avg_price=1.11,
            submitted_at=timestamp,
            filled_at=timestamp,
        )

    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        if symbol != self._contract.symbol:
            return None
        if len(self.submitted_orders) >= 2:
            self._broker_reports_flat = True
            return None
        return AlpacaPositionStatus(
            symbol=symbol,
            qty=2.0,
            qty_available=2.0,
            side="long",
            avg_entry_price=1.1,
        )

    def create_option_stream(self) -> FakeOptionStream:
        return FakeOptionStream(
            FakeQuoteMessage(
                symbol=self._contract.symbol,
                timestamp=datetime.now(tz=UTC) - timedelta(seconds=10),
                bid_price=1.1,
                ask_price=1.12,
            )
        )


class ReplacedOrderGateway(FakeGateway):
    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id == "order-2":
            timestamp = datetime(2026, 3, 20, 17, 13, 25, tzinfo=UTC)
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=6.0,
                filled_qty=2.0,
                side="sell",
                limit_price=1.46,
                status="replaced",
                filled_avg_price=1.46,
                submitted_at=timestamp,
                filled_at=timestamp,
            )
        return super().get_order(order_id)


class ReplacementOverfillGateway(FakeGateway):
    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        if order_id == "order-3":
            timestamp = datetime(2026, 3, 20, 17, 13, 25, tzinfo=UTC)
            return AlpacaOrderStatus(
                id=order_id,
                symbol=self._contract.symbol,
                qty=4.0,
                filled_qty=4.0,
                side="sell",
                limit_price=1.43,
                status="filled",
                filled_avg_price=1.455,
                submitted_at=timestamp,
                filled_at=timestamp,
            )
        return super().get_order(order_id)


def _build_candidate_bars(start: datetime) -> list[Candle]:
    candles: list[Candle] = []
    close = 600.0
    for index in range(80):
        timestamp = start + timedelta(minutes=index)
        if index < 48:
            close = 600.0 + (index * 0.001)
            volume = 100.0
        elif index < 54:
            close -= 0.025
            volume = 120.0
        elif index < 58:
            close += 0.03
            volume = 90.0
        else:
            close -= 0.03
            volume = 165.0 if index == 58 else 135.0

        candles.append(
            Candle(
                symbol="QQQ",
                timestamp=timestamp,
                open=close + 0.015,
                high=close + 0.03,
                low=close - 0.03,
                close=close,
                volume=volume,
            )
        )
    return candles


def test_live_trading_service_returns_no_candidate_before_entry_setup(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=FakeGateway(with_candidate=False),
        repository=repository,
        risk=RiskConfig(),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=False,
            wait_for_candidate_seconds=0.0,
        )
    )

    assert result.status == "no_candidate"


def test_live_trading_service_runs_preview_and_persists_session(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=FakeGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=False,
            wait_for_candidate_seconds=0.0,
        )
    )

    connection = connect(database_path)
    try:
        session_row = connection.execute(
            "SELECT status FROM live_trade_sessions WHERE session_id = ?",
            (result.session_id,),
        ).fetchone()
    finally:
        connection.close()

    assert result.status == "preview"
    assert result.selection is not None
    assert session_row is not None
    assert session_row["status"] == "preview"


def test_live_trading_service_runs_filled_paper_order_lifecycle(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    gateway = FakeGateway(with_candidate=True)
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.5,
        )
    )

    connection = connect(database_path)
    try:
        order_count = connection.execute("SELECT COUNT(*) AS count FROM live_orders").fetchone()
        fill_count = connection.execute("SELECT COUNT(*) AS count FROM live_fills").fetchone()
        event_types = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = ?
            ORDER BY id
            """,
            (result.session_id,),
        ).fetchall()
    finally:
        connection.close()

    assert result.status == "completed"
    assert result.realized_pnl > 0
    assert order_count is not None
    assert int(order_count["count"]) >= 2
    assert fill_count is not None
    assert int(fill_count["count"]) >= 2
    assert "trade_update_fill" in [row["event_type"] for row in event_types]


@time_machine.travel("2026-03-19 15:00:00+00:00", tick=True)
def test_live_trading_service_daemon_waits_for_open_and_keeps_running(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    now = datetime.now(tz=UTC)
    gateway = FakeGateway(
        with_candidate=False,
        market_clock=AlpacaMarketClock(
            timestamp=now,
            is_open=False,
            next_open=now + timedelta(seconds=0.1),
            next_close=now + timedelta(seconds=0.3),
        ),
    )
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            submit_orders=False,
            candidate_poll_seconds=0.05,
            max_runtime_seconds=0.35,
        )
    )

    assert result.status in {"market_closed", "runtime_limit"}
    assert result.detail.startswith(("Live engine watched", "Live engine reached"))
    assert result.trades_completed == 0


@time_machine.travel("2026-03-19 15:00:00+00:00", tick=True)
def test_live_trading_service_daemon_records_one_preview_then_closes(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    now = datetime.now(tz=UTC)
    gateway = FakeGateway(
        with_candidate=True,
        market_clock=AlpacaMarketClock(
            timestamp=now,
            is_open=True,
            next_open=now,
            next_close=now + timedelta(seconds=0.15),
        ),
    )
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            submit_orders=False,
            candidate_poll_seconds=0.05,
            max_runtime_seconds=0.25,
        )
    )

    assert result.status in {"market_closed", "runtime_limit"}
    assert result.selection is not None
    assert result.previews_seen == 1


@time_machine.travel("2026-03-19 15:00:00+00:00", tick=True)
def test_live_trading_service_daemon_switches_to_observe_only_after_trade_cap(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    now = datetime.now(tz=UTC)
    gateway = FakeGateway(
        with_candidate=True,
        market_clock=AlpacaMarketClock(
            timestamp=now,
            is_open=True,
            next_open=now,
            next_close=now + timedelta(seconds=0.15),
        ),
    )
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(max_trades_per_day=0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            submit_orders=False,
            candidate_poll_seconds=0.05,
            max_runtime_seconds=0.25,
        )
    )

    connection = connect(database_path)
    try:
        event_rows = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = ?
            ORDER BY id
            """,
            (result.session_id,),
        ).fetchall()
    finally:
        connection.close()

    assert result.status in {
        "market_closed_observe_only",
        "runtime_limit_observe_only",
    }
    assert "daily trade cap reached" in result.detail.lower()
    event_types = [row["event_type"] for row in event_rows]
    assert event_types[0] == "starting"
    assert "daily_trade_cap_reached" in event_types
    assert event_types[-1] == result.status


def test_live_trading_service_prepares_plans_with_selector_level_config(
    monkeypatch,
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    calls: list[tuple[float, int]] = []

    class FakePlanningService:
        def __init__(self, repository: object, *, level_config) -> None:  # noqa: ANN001
            self.repository = repository
            self.level_config = level_config

        def build_and_store(
            self,
            *,
            symbol: str,
            session_date,
            refresh_levels: bool,
            lookback_days: int,
        ):
            calls.append((self.level_config.near_price_band_pct, lookback_days))
            return type(
                "PlanResult",
                (),
                {"stored_level_count": 12, "in_play_level_count": 4},
            )()

    monkeypatch.setattr(live_trading_module, "PlanningService", FakePlanningService)
    service = LiveTradingService(
        gateway=FakeGateway(with_candidate=False),
        repository=repository,
        risk=RiskConfig(),
        selector_config=PortfolioSelectorConfig(
            historical_lookback_days=365,
            level_detection=historical_level_detection_config(),
        ),
    )

    service._prepare_daily_plans(
        session_id="session-1",
        session_date=to_market_time(datetime.now(tz=UTC)).date(),
        underlyings=("QQQ",),
    )

    assert calls == [(0.04, 365)]


def test_stop_grace_until_for_selection_returns_targeted_iwm_confirmed_bullish_grace() -> None:
    opened_at = datetime(2026, 3, 19, 15, 0, tzinfo=UTC)
    selection = LiveSelection(
        candidate=PortfolioCandidate(
            symbol="IWM",
            setup=SETUPS[1],
            bias=Bias.BULLISH,
            candle=Candle(
                symbol="IWM",
                timestamp=opened_at,
                open=262.0,
                high=262.2,
                low=261.8,
                close=262.1,
                volume=5_000.0,
            ),
            volume_ratio=2.1,
            score_feature=10.0,
            reason="IWM confirmed bullish trend with volume_ratio=2.10",
            level_price=None,
            level_strength=0.0,
            level_score=0.0,
            has_qualifying_level_context=False,
        ),
        contract=OptionContract(
            symbol="IWM260319C00263000",
            underlying="IWM",
            expiration="2026-03-19",
            strike=263.0,
            right=OptionRight.CALL,
        ),
        entry_limit_price=1.0,
        quantity=2,
        stop_price=0.75,
        selection_score=8.0,
    )

    stop_grace_until = live_trading_module._stop_grace_until_for_selection(
        selection=selection,
        opened_at=opened_at,
    )

    assert stop_grace_until == opened_at + timedelta(minutes=15)


def test_stop_grace_until_for_selection_returns_none_for_non_targeted_candidate() -> None:
    opened_at = datetime(2026, 3, 19, 15, 0, tzinfo=UTC)
    selection = LiveSelection(
        candidate=PortfolioCandidate(
            symbol="QQQ",
            setup=SETUPS[0],
            bias=Bias.BULLISH,
            candle=Candle(
                symbol="QQQ",
                timestamp=opened_at,
                open=610.0,
                high=610.2,
                low=609.8,
                close=610.1,
                volume=5_000.0,
            ),
            volume_ratio=1.6,
            score_feature=9.0,
            reason="QQQ early bullish trend with volume_ratio=1.60",
            level_price=None,
            level_strength=0.0,
            level_score=0.0,
            has_qualifying_level_context=False,
        ),
        contract=OptionContract(
            symbol="QQQ260319C00611000",
            underlying="QQQ",
            expiration="2026-03-19",
            strike=611.0,
            right=OptionRight.CALL,
        ),
        entry_limit_price=1.0,
        quantity=2,
        stop_price=0.7,
        selection_score=8.0,
    )

    stop_grace_until = live_trading_module._stop_grace_until_for_selection(
        selection=selection,
        opened_at=opened_at,
    )

    assert stop_grace_until is None


def test_live_trading_service_loads_full_level_book_for_selection(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_date = to_market_time(datetime.now(tz=UTC)).date()
    repository.save_historical_levels(
        symbol="QQQ",
        as_of_date=session_date,
        lookback_days=365,
        level_config=historical_level_detection_config(),
        levels=[
            DetectedLevel(
                price=600.0,
                lower_bound=599.8,
                upper_bound=600.2,
                touch_count=4,
                swing_high_touches=4,
                swing_low_touches=0,
                first_seen=datetime(2025, 12, 20, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=6.0,
                source_prices=(599.8, 600.0, 600.1, 600.2),
            ),
            DetectedLevel(
                price=612.0,
                lower_bound=611.7,
                upper_bound=612.3,
                touch_count=3,
                swing_high_touches=3,
                swing_low_touches=0,
                first_seen=datetime(2025, 10, 15, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 2, 27, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=5.0,
                source_prices=(611.7, 612.0, 612.3),
            ),
        ],
    )
    service = LiveTradingService(
        gateway=FakeGateway(with_candidate=False),
        repository=repository,
        risk=RiskConfig(),
        selector_config=PortfolioSelectorConfig(
            historical_lookback_days=365,
            level_detection=historical_level_detection_config(),
        ),
    )

    loaded_levels = service._load_historical_levels(symbol="QQQ", session_date=session_date)  # noqa: SLF001

    assert [level.price for level in loaded_levels] == [600.0, 612.0]


def test_live_trading_service_handles_shutdown_close_unavailable_without_crashing(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    gateway = UnavailableExitGateway(with_candidate=True)
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
        )
    )

    connection = connect(database_path)
    try:
        event_rows = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = ?
            ORDER BY id
            """,
            (result.session_id,),
        ).fetchall()
    finally:
        connection.close()

    assert result.status == "shutdown_close_unavailable"
    assert result.detail == "shutdown close unavailable"
    assert "exit_quantity_unavailable" in [row["event_type"] for row in event_rows]


def test_live_trading_service_persists_canceled_entry_order_after_fill_timeout(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=NoFillGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            entry_fill_timeout_seconds=0.0,
        )
    )

    connection = connect(database_path)
    try:
        canceled_order = connection.execute(
            """
            SELECT status, reason
            FROM live_orders
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (result.session_id,),
        ).fetchone()
    finally:
        connection.close()

    assert result.status == "entry_unfilled"
    assert canceled_order is not None
    assert canceled_order["status"] == "canceled"
    assert canceled_order["reason"] == "entry timeout cancel"


def test_live_trading_service_keeps_partial_entry_fill_and_cancels_remainder(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=PartialFillGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
        )
    )

    connection = connect(database_path)
    try:
        entry_order = connection.execute(
            """
            SELECT status, quantity
            FROM live_orders
            WHERE order_id = 'order-1'
            """
        ).fetchone()
        entry_fill = connection.execute(
            """
            SELECT quantity, event_type, reason
            FROM live_fills
            WHERE order_id = 'order-1'
            ORDER BY id
            LIMIT 1
            """
        ).fetchone()
        event_types = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = ?
            ORDER BY id
            """,
            (result.session_id,),
        ).fetchall()
    finally:
        connection.close()

    assert result.status == "completed"
    assert result.status != "entry_unfilled"
    assert entry_order is not None
    assert entry_order["status"] == "canceled"
    assert int(entry_order["quantity"]) == 1
    assert entry_fill is not None
    assert int(entry_fill["quantity"]) == 1
    assert entry_fill["event_type"] == "fill"
    assert entry_fill["reason"] == "entry fill"
    assert "trade_update_partial_fill" in [row["event_type"] for row in event_types]
    assert "entry_order_partially_filled" in [row["event_type"] for row in event_types]


def test_live_trading_service_persists_shutdown_close_order(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    gateway = FakeGateway(with_candidate=True)
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
        )
    )

    connection = connect(database_path)
    try:
        shutdown_close_order = connection.execute(
            """
            SELECT status, reason
            FROM live_orders
            WHERE reason = 'shutdown close'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    finally:
        connection.close()

    assert shutdown_close_order is not None
    assert shutdown_close_order["reason"] == "shutdown close"


def test_live_trading_service_persists_reduced_shutdown_close_quantity(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=ReducedExitGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
        )
    )

    connection = connect(database_path)
    try:
        shutdown_close_order = connection.execute(
            """
            SELECT quantity, reason
            FROM live_orders
            WHERE reason = 'shutdown close'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    finally:
        connection.close()

    assert shutdown_close_order is not None
    assert int(shutdown_close_order["quantity"]) == 1


def test_persist_trade_update_order_state_confirms_exit_and_updates_live_order(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=FakeGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(),
    )
    order_registry = live_trading_module._OrderRegistry()
    submitted_at = datetime(2026, 3, 20, 14, 55, tzinfo=UTC)
    order_registry.register(
        order_id="order-2",
        action="sell_to_close",
        reason="shutdown close",
        submitted_at=submitted_at,
    )
    update = live_trading_module._ObservedTradeUpdate(
        order_id="order-2",
        symbol="QQQ260320P00601000",
        event="new",
        status="new",
        quantity=0,
        price=None,
        timestamp=submitted_at + timedelta(seconds=1),
    )

    service._persist_trade_update_order_state(
        session_id="session-1",
        update=update,
        order_registry=order_registry,
    )

    connection = connect(database_path)
    try:
        order_row = connection.execute(
            "SELECT status, reason FROM live_orders WHERE order_id = 'order-2'"
        ).fetchone()
        event_types = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = 'session-1'
            ORDER BY id
            """
        ).fetchall()
    finally:
        connection.close()

    assert order_row is not None
    assert order_row["status"] == "filled"
    assert order_row["reason"] == "shutdown close"
    assert [row["event_type"] for row in event_types] == ["exit_order_confirmed"]


def test_persist_trade_update_order_state_tracks_replaced_linkage(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=ReplacedOrderGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(),
    )
    order_registry = live_trading_module._OrderRegistry()
    submitted_at = datetime(2026, 3, 20, 17, 13, 25, tzinfo=UTC)
    order_registry.register(
        order_id="order-2",
        action="sell_to_close",
        reason="shutdown close",
        submitted_at=submitted_at,
    )
    update = live_trading_module._ObservedTradeUpdate(
        order_id="order-2",
        symbol="QQQ260320P00601000",
        event="replaced",
        status="replaced",
        quantity=2,
        price=1.46,
        timestamp=submitted_at + timedelta(milliseconds=200),
        replaced_by_order_id="order-3",
        replaced_at=submitted_at + timedelta(milliseconds=200),
    )

    service._persist_trade_update_order_state(
        session_id="session-1",
        update=update,
        order_registry=order_registry,
    )

    connection = connect(database_path)
    try:
        order_row = connection.execute(
            """
            SELECT status, replaced_by_order_id, replaced_at_utc
            FROM live_orders
            WHERE order_id = 'order-2'
            """
        ).fetchone()
    finally:
        connection.close()

    assert order_row is not None
    assert order_row["status"] == "replaced"
    assert order_row["replaced_by_order_id"] == "order-3"
    assert order_row["replaced_at_utc"] is not None


def test_reconcile_working_exit_order_uses_trade_update_fill_delta_for_replacement(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=ReplacementOverfillGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(),
    )
    order_registry = live_trading_module._OrderRegistry()
    submitted_at = datetime(2026, 3, 20, 17, 13, 25, tzinfo=UTC)
    order_registry.register(
        order_id="order-3",
        action="sell_to_close",
        reason="shutdown close",
        submitted_at=submitted_at,
    )
    trade_updates = live_trading_module._TradeUpdateState()
    trade_updates.record(
        live_trading_module._ObservedTradeUpdate(
            order_id="order-3",
            symbol="QQQ260320P00601000",
            event="fill",
            status="filled",
            quantity=2,
            price=1.45,
            timestamp=submitted_at + timedelta(milliseconds=300),
            position_qty=2,
        )
    )
    position = live_trading_module.ManagedPosition(
        contract=OptionContract(
            symbol="QQQ260320P00601000",
            underlying="QQQ",
            expiration="2026-03-20",
            strike=601.0,
            right=OptionRight.PUT,
        ),
        opened_at=submitted_at - timedelta(minutes=1),
        quantity=4,
        entry_price=1.29,
        stop_price=1.0,
        take_profit_levels=(1.5,),
    )
    working_exit = live_trading_module._WorkingExitOrder(
        order_id="order-3",
        symbol="QQQ260320P00601000",
        reason="shutdown close",
        submitted_at=submitted_at,
        limit_price=1.43,
    )

    position, working_exit = service._reconcile_working_exit_order(
        session_id="session-1",
        position=position,
        working_exit=working_exit,
        order_registry=order_registry,
        trade_updates=trade_updates,
    )

    connection = connect(database_path)
    try:
        fill_row = connection.execute(
            """
            SELECT quantity, price
            FROM live_fills
            WHERE order_id = 'order-3'
            """
        ).fetchone()
    finally:
        connection.close()

    assert position.open_quantity == 2
    assert working_exit is None
    assert fill_row is not None
    assert fill_row["quantity"] == 2
    assert float(fill_row["price"]) == 1.45


def test_live_trading_service_reprices_shutdown_close_until_filled(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    gateway = ShutdownReplaceGateway(with_candidate=True)
    service = LiveTradingService(
        gateway=gateway,
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
            entry_fill_timeout_seconds=2.2,
        )
    )

    connection = connect(database_path)
    try:
        shutdown_orders = connection.execute(
            """
            SELECT order_id, status, reason
            FROM live_orders
            WHERE reason = 'shutdown close'
            ORDER BY id
            """
        ).fetchall()
        event_types = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = ?
            ORDER BY id
            """,
            (result.session_id,),
        ).fetchall()
    finally:
        connection.close()

    assert result.status == "completed"
    assert gateway.replaced_orders == [("order-2", 2, 1.26)]
    assert [row["order_id"] for row in shutdown_orders] == ["order-2", "order-3"]
    assert "exit_order_repriced" in [row["event_type"] for row in event_types]


def test_live_trading_service_marks_session_open_when_shutdown_close_still_working(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=ResidualShutdownGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
            entry_fill_timeout_seconds=2.2,
        )
    )

    connection = connect(database_path)
    try:
        event_types = connection.execute(
            """
            SELECT event_type
            FROM live_session_events
            WHERE session_id = ?
            ORDER BY id
            """,
            (result.session_id,),
        ).fetchall()
    finally:
        connection.close()

    assert result.status == "position_still_open"
    assert "residual_position_open" in [row["event_type"] for row in event_types]


def test_live_trading_service_handles_shutdown_reprice_returning_none(
    monkeypatch,
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=ResidualShutdownGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    monkeypatch.setattr(
        LiveTradingService,
        "_reprice_working_exit_order",
        lambda self, **kwargs: None,
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
            entry_fill_timeout_seconds=2.2,
        )
    )

    assert result.status == "position_still_open"


def test_live_trading_service_reconciles_late_shutdown_fill_when_broker_is_flat(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = LiveTradingService(
        gateway=LateShutdownFillGateway(with_candidate=True),
        repository=repository,
        risk=RiskConfig(max_position_capital=500.0, max_daily_loss=500.0),
    )

    result = service.run(
        LiveTradingConfig(
            underlyings=("QQQ",),
            daemon_mode=False,
            submit_orders=True,
            wait_for_candidate_seconds=0.0,
            manage_position_seconds=0.0,
            entry_fill_timeout_seconds=1.0,
        )
    )

    connection = connect(database_path)
    try:
        shutdown_order = connection.execute(
            """
            SELECT status
            FROM live_orders
            WHERE reason = 'shutdown close'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        shutdown_fill = connection.execute(
            """
            SELECT quantity, price
            FROM live_fills
            WHERE reason = 'shutdown close'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    finally:
        connection.close()

    assert result.status == "completed"
    assert shutdown_order is not None
    assert shutdown_order["status"] == "filled"
    assert shutdown_fill is not None
    assert shutdown_fill["quantity"] == 2
