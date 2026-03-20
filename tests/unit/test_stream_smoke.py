from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

from codex_trader.domain.models import Candle, OptionContract, OptionRight
from codex_trader.services.stream_smoke import (
    TEST_STOCK_STREAM_URL,
    TEST_STOCK_SYMBOL,
    StreamChannelStatus,
    StreamSmokeConfig,
    StreamSmokeService,
)


class FakeStream:
    def __init__(self, *, messages: int = 0, fail: str | None = None) -> None:
        self.messages = messages
        self.fail = fail
        self.handlers: list = []
        self.stopped = False
        self.closed = False

    def subscribe_bars(self, handler, *symbols) -> None:  # noqa: ANN001
        self.handlers.append(handler)

    def subscribe_quotes(self, handler, *symbols) -> None:  # noqa: ANN001
        self.handlers.append(handler)

    def subscribe_trades(self, handler, *symbols) -> None:  # noqa: ANN001
        self.handlers.append(handler)

    def subscribe_trade_updates(self, handler) -> None:  # noqa: ANN001
        self.handlers.append(handler)

    def run(self) -> None:
        if self.fail is not None:
            raise RuntimeError(self.fail)
        for _ in range(self.messages):
            for handler in self.handlers:
                asyncio.run(handler(object()))

    def stop_ws(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class FakeGateway:
    def __init__(
        self,
        *,
        stock_messages: int = 0,
        option_messages: int = 0,
        trade_messages: int = 0,
        stock_fail: str | None = None,
    ) -> None:
        self.stock_stream = FakeStream(messages=stock_messages, fail=stock_fail)
        self.option_stream = FakeStream(messages=option_messages)
        self.trade_stream = FakeStream(messages=trade_messages)
        self.stock_url_override: str | None = None
        self.stock_test_mode = False

    def create_stock_stream(
        self,
        *,
        test_mode: bool = False,
        url_override: str | None = None,
    ) -> FakeStream:
        self.stock_test_mode = test_mode
        self.stock_url_override = url_override
        return self.stock_stream

    def create_option_stream(self) -> FakeStream:
        return self.option_stream

    def create_trading_stream(self) -> FakeStream:
        return self.trade_stream

    def fetch_stock_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        return [
            Candle(
                symbol=symbol,
                timestamp=end - timedelta(minutes=1),
                open=599.5,
                high=600.2,
                low=599.2,
                close=600.0,
                volume=1000.0,
            )
        ]

    def fetch_option_contracts(self, underlying: str, expiration: date) -> list[OptionContract]:
        return [
            OptionContract(
                symbol=f"{underlying}260318C00600000",
                underlying=underlying,
                expiration=expiration.isoformat(),
                strike=600.0,
                right=OptionRight.CALL,
            ),
            OptionContract(
                symbol=f"{underlying}260318P00600000",
                underlying=underlying,
                expiration=expiration.isoformat(),
                strike=600.0,
                right=OptionRight.PUT,
            ),
            OptionContract(
                symbol=f"{underlying}260318C00601000",
                underlying=underlying,
                expiration=expiration.isoformat(),
                strike=601.0,
                right=OptionRight.CALL,
            ),
        ]


def test_build_option_watchlist_prefers_near_atm_contracts() -> None:
    service = StreamSmokeService(FakeGateway())

    result = service.build_option_watchlist(
        StreamSmokeConfig(
            underlying="QQQ",
            expiration=date(2026, 3, 18),
            option_contract_limit=2,
        )
    )

    assert result == (
        "QQQ260318C00600000",
        "QQQ260318P00600000",
    )


def test_build_option_watchlist_prefers_explicit_symbols() -> None:
    service = StreamSmokeService(FakeGateway())

    result = service.build_option_watchlist(
        StreamSmokeConfig(
            option_symbols=("SPY260318C00600000", "SPY260318P00600000"),
        )
    )

    assert result == ("SPY260318C00600000", "SPY260318P00600000")


def test_stream_smoke_marks_silent_optional_channels_as_passed() -> None:
    service = StreamSmokeService(FakeGateway(stock_messages=1))

    result = service.run(
        StreamSmokeConfig(
            underlying="SPY",
            expiration=date(2026, 3, 18),
            duration_seconds=0.0,
            option_contract_limit=1,
            require_option_messages=False,
            require_trade_update_messages=False,
        )
    )

    assert result.stock.passed is True
    assert result.option.passed is True
    assert result.trading.passed is True
    assert result.passed is True


def test_stream_smoke_marks_silent_required_option_channel_as_failed() -> None:
    service = StreamSmokeService(FakeGateway(stock_messages=1, option_messages=0))

    result = service.run(
        StreamSmokeConfig(
            underlying="SPY",
            expiration=date(2026, 3, 18),
            duration_seconds=0.0,
            option_contract_limit=1,
            require_option_messages=True,
            require_trade_update_messages=False,
        )
    )

    assert result.stock.passed is True
    assert result.option.passed is False
    assert result.trading.passed is True
    assert result.passed is False


def test_stream_smoke_stops_streams_and_uses_test_stock_url() -> None:
    gateway = FakeGateway(stock_messages=1, option_messages=1, trade_messages=0)
    service = StreamSmokeService(gateway)

    result = service.run(
        StreamSmokeConfig(
            underlying="SPY",
            expiration=date(2026, 3, 18),
            duration_seconds=0.0,
            option_symbols=("SPY260318C00600000",),
            stock_test_mode=True,
            require_option_messages=True,
            require_trade_update_messages=False,
        )
    )

    assert gateway.stock_test_mode is True
    assert gateway.stock_url_override == TEST_STOCK_STREAM_URL
    assert result.stock.subscribed_symbols == (TEST_STOCK_SYMBOL,)
    assert gateway.stock_stream.stopped is True
    assert gateway.option_stream.stopped is True
    assert gateway.trade_stream.stopped is True
    assert result.stock.messages_received == 1
    assert result.option.messages_received == 2


def test_stream_smoke_captures_stream_failures() -> None:
    service = StreamSmokeService(FakeGateway(stock_fail="boom"))

    result = service.run(
        StreamSmokeConfig(
            underlying="SPY",
            expiration=date(2026, 3, 18),
            duration_seconds=0.0,
            require_stock_messages=False,
        )
    )

    assert result.stock.error == "boom"
    assert result.passed is False
    assert isinstance(
        StreamChannelStatus(
            name="stock",
            required_message=True,
        ).first_message_et,
        type(None),
    )
