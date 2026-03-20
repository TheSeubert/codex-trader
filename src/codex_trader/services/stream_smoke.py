"""Bounded websocket smoke tests for Alpaca stock, option, and trading streams."""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from codex_trader.domain.models import Candle, OptionContract
from codex_trader.utils.time import ensure_utc, session_bounds_utc, to_market_time

TEST_STOCK_STREAM_URL = "wss://stream.data.alpaca.markets/v2/test"
TEST_STOCK_SYMBOL = "FAKEPACA"


class StockStreamProtocol(Protocol):
    """Minimal stock stream interface required by the smoke test."""

    def subscribe_bars(self, handler: Callable[[Any], Any], *symbols: str) -> None:
        """Subscribe to stock bars."""

    def subscribe_trades(self, handler: Callable[[Any], Any], *symbols: str) -> None:
        """Subscribe to stock trades."""

    def run(self) -> None:
        """Run the websocket client."""

    def stop_ws(self) -> None:
        """Request a websocket stop."""


class OptionStreamProtocol(Protocol):
    """Minimal option stream interface required by the smoke test."""

    def subscribe_quotes(self, handler: Callable[[Any], Any], *symbols: str) -> None:
        """Subscribe to option quotes."""

    def subscribe_trades(self, handler: Callable[[Any], Any], *symbols: str) -> None:
        """Subscribe to option trades."""

    def run(self) -> None:
        """Run the websocket client."""

    def stop_ws(self) -> None:
        """Request a websocket stop."""


class TradingStreamProtocol(Protocol):
    """Minimal trading stream interface required by the smoke test."""

    def subscribe_trade_updates(self, handler: Callable[[Any], Any]) -> None:
        """Subscribe to trading updates."""

    def run(self) -> None:
        """Run the websocket client."""

    def stop_ws(self) -> None:
        """Request a websocket stop."""


class StreamGatewayProtocol(Protocol):
    """Gateway surface consumed by the smoke-test service."""

    def create_stock_stream(
        self,
        *,
        test_mode: bool = False,
        url_override: str | None = None,
    ) -> StockStreamProtocol:
        """Create the stock stream."""

    def create_option_stream(self) -> OptionStreamProtocol:
        """Create the option stream."""

    def create_trading_stream(self) -> TradingStreamProtocol:
        """Create the trade update stream."""

    def fetch_stock_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        """Fetch recent stock bars."""

    def fetch_option_contracts(
        self,
        underlying: str,
        expiration: date,
    ) -> list[OptionContract]:
        """Fetch option contracts for an expiration."""


@dataclass(frozen=True)
class StreamSmokeConfig:
    """Configuration for a bounded live-stream smoke test."""

    underlying: str = "SPY"
    expiration: date | None = None
    duration_seconds: float = 10.0
    option_contract_limit: int = 2
    option_symbols: tuple[str, ...] = ()
    stock_symbol: str | None = None
    stock_test_mode: bool = False
    require_stock_messages: bool = True
    require_option_messages: bool = False
    require_trade_update_messages: bool = False

    @property
    def resolved_stock_symbol(self) -> str:
        """Return the subscribed stock symbol."""
        if self.stock_test_mode:
            return TEST_STOCK_SYMBOL
        return self.stock_symbol or self.underlying

    @property
    def resolved_expiration(self) -> date:
        """Return the target option expiration."""
        return self.expiration or datetime.now(tz=UTC).date()


@dataclass
class StreamChannelStatus:
    """Mutable status for one websocket channel during a smoke test."""

    name: str
    required_message: bool
    subscribed_symbols: tuple[str, ...] = ()
    messages_received: int = 0
    first_message_at: datetime | None = None
    error: str | None = None
    skipped_reason: str | None = None
    started: bool = False
    stopped_cleanly: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def record_message(self, timestamp: datetime | None) -> None:
        """Update counters for one observed websocket payload."""
        observed_at = ensure_utc(timestamp or datetime.now(tz=UTC))
        with self._lock:
            self.messages_received += 1
            if self.first_message_at is None:
                self.first_message_at = observed_at

    @property
    def passed(self) -> bool:
        """Return whether the channel satisfied its smoke-test requirement."""
        if self.error is not None:
            return False
        if self.skipped_reason is not None:
            return not self.required_message
        if self.required_message:
            return self.messages_received > 0
        return self.started

    @property
    def first_message_et(self) -> str | None:
        """Return the first message timestamp in ET if available."""
        if self.first_message_at is None:
            return None
        return to_market_time(self.first_message_at).isoformat()


@dataclass(frozen=True)
class StreamSmokeResult:
    """Structured summary returned by the smoke-test service."""

    config: StreamSmokeConfig
    started_at: datetime
    finished_at: datetime
    stock: StreamChannelStatus
    option: StreamChannelStatus
    trading: StreamChannelStatus
    option_watchlist: tuple[str, ...]

    @property
    def passed(self) -> bool:
        """Return whether every required channel passed."""
        return all(
            channel.passed
            for channel in (
                self.stock,
                self.option,
                self.trading,
            )
        )


class StreamSmokeService:
    """Run bounded live-stream smoke tests against Alpaca websocket clients."""

    def __init__(self, gateway: StreamGatewayProtocol) -> None:
        self._gateway = gateway

    def build_option_watchlist(self, config: StreamSmokeConfig) -> tuple[str, ...]:
        """Return a small near-the-money option watchlist for smoke subscriptions."""
        if config.option_symbols:
            return config.option_symbols

        limit = max(config.option_contract_limit, 0)
        if limit == 0:
            return ()

        price = self._latest_underlying_price(
            symbol=config.underlying,
            session_date=config.resolved_expiration,
        )
        if price is None:
            return ()

        contracts = self._gateway.fetch_option_contracts(
            underlying=config.underlying,
            expiration=config.resolved_expiration,
        )
        if not contracts:
            return ()

        calls = sorted(
            (contract for contract in contracts if contract.right.value == "call"),
            key=lambda contract: (abs(contract.strike - price), contract.strike),
        )
        puts = sorted(
            (contract for contract in contracts if contract.right.value == "put"),
            key=lambda contract: (abs(contract.strike - price), contract.strike),
        )

        selected: list[OptionContract] = []
        per_side = max(limit // 2, 1)
        selected.extend(calls[:per_side])
        selected.extend(puts[:per_side])

        if len(selected) < limit:
            remainder = sorted(
                [
                    contract
                    for contract in contracts
                    if contract.symbol not in {item.symbol for item in selected}
                ],
                key=lambda contract: (abs(contract.strike - price), contract.symbol),
            )
            selected.extend(remainder[: limit - len(selected)])

        return tuple(item.symbol for item in selected[:limit])

    def run(self, config: StreamSmokeConfig) -> StreamSmokeResult:
        """Run the smoke test for the configured duration and return channel statuses."""
        started_at = datetime.now(tz=UTC)
        option_watchlist = self.build_option_watchlist(config)
        stock_status = StreamChannelStatus(
            name="stock_stream",
            required_message=config.require_stock_messages,
            subscribed_symbols=(config.resolved_stock_symbol,),
        )
        option_status = StreamChannelStatus(
            name="option_quotes",
            required_message=config.require_option_messages,
            subscribed_symbols=option_watchlist,
        )
        trading_status = StreamChannelStatus(
            name="trade_updates",
            required_message=config.require_trade_update_messages,
        )

        stock_stream = self._gateway.create_stock_stream(
            test_mode=config.stock_test_mode,
            url_override=TEST_STOCK_STREAM_URL if config.stock_test_mode else None,
        )
        option_stream = self._gateway.create_option_stream()
        trading_stream = self._gateway.create_trading_stream()

        async def handle_stock(message: Any) -> None:
            stock_status.record_message(_extract_timestamp(message))

        async def handle_option(message: Any) -> None:
            option_status.record_message(_extract_timestamp(message))

        async def handle_trade_update(message: Any) -> None:
            trading_status.record_message(_extract_timestamp(message))

        if config.stock_test_mode:
            stock_stream.subscribe_trades(handle_stock, config.resolved_stock_symbol)
        else:
            stock_stream.subscribe_bars(handle_stock, config.resolved_stock_symbol)
        stock_status.started = True

        if option_watchlist:
            option_stream.subscribe_quotes(handle_option, *option_watchlist)
            option_stream.subscribe_trades(handle_option, *option_watchlist)
            option_status.started = True
        else:
            option_status.skipped_reason = "No option watchlist symbols were resolved."

        trading_stream.subscribe_trade_updates(handle_trade_update)
        trading_status.started = True

        runners = [
            _StreamRunner(stream=stock_stream, status=stock_status),
            _StreamRunner(stream=option_stream, status=option_status),
            _StreamRunner(stream=trading_stream, status=trading_status),
        ]
        for runner in runners:
            runner.start()

        try:
            time.sleep(max(config.duration_seconds, 0.0))
        finally:
            for runner in runners:
                runner.stop()
            for runner in runners:
                runner.join()

        return StreamSmokeResult(
            config=config,
            started_at=started_at,
            finished_at=datetime.now(tz=UTC),
            stock=stock_status,
            option=option_status,
            trading=trading_status,
            option_watchlist=option_watchlist,
        )

    def _latest_underlying_price(self, symbol: str, session_date: date) -> float | None:
        session_start, session_end = session_bounds_utc(session_date)
        now = datetime.now(tz=UTC)
        if now <= session_start:
            start = now - timedelta(days=2)
            end = now
        else:
            start = session_start
            end = min(session_end, now + timedelta(minutes=1))
        bars = self._gateway.fetch_stock_bars(
            symbol=symbol,
            start=start,
            end=end,
        )
        if not bars:
            return None
        return bars[-1].close


class _StreamRunner:
    """Run and stop one websocket client in a dedicated thread."""

    def __init__(self, stream: Any, status: StreamChannelStatus) -> None:
        self._stream = stream
        self._status = status
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        """Start the stream thread."""
        self._thread.start()

    def stop(self) -> None:
        """Ask the stream to stop using the first supported method."""
        for method_name in ("stop_ws", "stop", "close"):
            stop_method = getattr(self._stream, method_name, None)
            if callable(stop_method):
                try:
                    _invoke_stream_method(self._stream, stop_method)
                except Exception as exc:  # noqa: BLE001
                    self._status.error = self._status.error or str(exc)
        close_method = getattr(self._stream, "close", None)
        if callable(close_method):
            try:
                _invoke_stream_method(self._stream, close_method)
            except Exception as exc:  # noqa: BLE001
                self._status.error = self._status.error or str(exc)

    def join(self, timeout: float = 2.0) -> None:
        """Join the runner thread for a bounded time."""
        self._thread.join(timeout=timeout)
        self._status.stopped_cleanly = not self._thread.is_alive()

    def _run(self) -> None:
        try:
            self._stream.run()
        except Exception as exc:  # noqa: BLE001
            self._status.error = str(exc)


def _extract_timestamp(message: Any) -> datetime | None:
    """Best-effort extraction of a timestamp attribute from Alpaca payloads."""
    timestamp = getattr(message, "timestamp", None)
    if timestamp is None:
        timestamp = getattr(message, "at", None)
    if timestamp is None:
        return None
    return ensure_utc(timestamp)


def _invoke_stream_method(stream: Any, method: Callable[[], Any]) -> None:
    """Run a sync or async stream method against the stream's event loop when needed."""
    result = method()
    if not inspect.isawaitable(result):
        return

    loop = getattr(stream, "_loop", None)
    if loop is not None and loop.is_running():
        future = asyncio.run_coroutine_threadsafe(result, loop)
        future.result(timeout=1)
        return

    asyncio.run(result)
