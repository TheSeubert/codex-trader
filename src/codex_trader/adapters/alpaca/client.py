"""Thin Alpaca SDK wrapper used by CLI and services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from alpaca.common.exceptions import APIError
from alpaca.data.enums import DataFeed, OptionsFeed
from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.live.option import OptionDataStream
from alpaca.data.live.stock import StockDataStream
from alpaca.data.requests import OptionBarsRequest, OptionChainRequest, StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import ContractType, OrderSide, PositionIntent, TimeInForce
from alpaca.trading.requests import (
    GetCalendarRequest,
    GetOptionContractsRequest,
    LimitOrderRequest,
    ReplaceOrderRequest,
)
from alpaca.trading.stream import TradingStream

from codex_trader.config.settings import AppConfig
from codex_trader.domain.models import Candle, OptionContract, OptionQuote, OptionRight
from codex_trader.utils.time import ensure_utc, to_market_time


def _to_option_right(value: str) -> OptionRight:
    if value.lower() == "call":
        return OptionRight.CALL
    return OptionRight.PUT


@dataclass
class AlpacaOrderPreview:
    """A simple representation of a submitted order."""

    id: str
    symbol: str
    qty: float
    side: str
    limit_price: float | None
    status: str


@dataclass
class AlpacaOrderStatus:
    """A normalized order status payload for reconciliation."""

    id: str
    symbol: str
    qty: float
    filled_qty: float
    side: str
    limit_price: float | None
    status: str
    filled_avg_price: float | None
    submitted_at: datetime | None
    filled_at: datetime | None
    replaced_at: datetime | None = None
    replaced_by: str | None = None
    replaces: str | None = None


@dataclass
class AlpacaMarketClock:
    """A normalized market clock payload for live engine scheduling."""

    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


@dataclass
class AlpacaPositionStatus:
    """A normalized open-position payload for one symbol."""

    symbol: str
    qty: float
    qty_available: float
    side: str
    avg_entry_price: float | None


class AlpacaGateway:
    """Compose the Alpaca trading, data, and stream clients."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self.trading = TradingClient(
            api_key=config.alpaca.key,
            secret_key=config.alpaca.secret,
            paper=config.alpaca.paper,
        )
        self.stocks = StockHistoricalDataClient(
            api_key=config.alpaca.key,
            secret_key=config.alpaca.secret,
        )
        self.options = OptionHistoricalDataClient(
            api_key=config.alpaca.key,
            secret_key=config.alpaca.secret,
        )

    def account_overview(self) -> dict[str, str | bool]:
        """Fetch a small account overview."""
        account = self.trading.get_account()
        clock = self.get_market_clock()
        return {
            "account_status": str(account.status),
            "buying_power": str(account.buying_power),
            "trading_blocked": bool(account.trading_blocked),
            "options_approved_level": str(getattr(account, "options_approved_level", "")),
            "options_trading_level": str(getattr(account, "options_trading_level", "")),
            "clock_open": bool(clock.is_open),
            "clock_timestamp_et": to_market_time(clock.timestamp).isoformat(),
        }

    def get_market_clock(self) -> AlpacaMarketClock:
        """Fetch the Alpaca market clock."""
        clock = self.trading.get_clock()
        return AlpacaMarketClock(
            timestamp=clock.timestamp.astimezone(UTC),
            is_open=bool(clock.is_open),
            next_open=clock.next_open.astimezone(UTC),
            next_close=clock.next_close.astimezone(UTC),
        )

    def fetch_stock_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        timeframe: TimeFrame = TimeFrame.Minute,
    ) -> list[Candle]:
        """Fetch historical stock bars."""
        request = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=timeframe,
            start=ensure_utc(start),
            end=ensure_utc(end),
            feed=DataFeed.IEX,
        )
        result = self.stocks.get_stock_bars(request)
        symbol_bars = result.data.get(symbol, [])
        candles: list[Candle] = []
        for bar in symbol_bars:
            candles.append(
                Candle(
                    symbol=symbol,
                    timestamp=bar.timestamp.astimezone(UTC),
                    open=float(bar.open),
                    high=float(bar.high),
                    low=float(bar.low),
                    close=float(bar.close),
                    volume=float(bar.volume),
                )
            )
        return candles

    def fetch_option_contracts(
        self,
        underlying: str,
        expiration: date,
        option_right: OptionRight | None = None,
    ) -> list[OptionContract]:
        """Fetch option contracts from the trading API."""
        contract_type = None
        if option_right is not None:
            contract_type = (
                ContractType.CALL if option_right is OptionRight.CALL else ContractType.PUT
            )
        request = GetOptionContractsRequest(
            underlying_symbols=[underlying],
            expiration_date=expiration.isoformat(),
            type=contract_type,
        )
        response = self.trading.get_option_contracts(request)
        contracts = response.option_contracts or []
        return [
            OptionContract(
                symbol=contract.symbol,
                underlying=contract.underlying_symbol,
                expiration=contract.expiration_date.isoformat(),
                strike=float(contract.strike_price),
                right=_to_option_right(contract.type.value),
                open_interest=int(contract.open_interest) if contract.open_interest else None,
            )
            for contract in contracts
        ]

    def fetch_option_chain(
        self,
        underlying: str,
        expiration: date,
        option_right: OptionRight | None = None,
    ) -> list[tuple[OptionContract, OptionQuote | None, float | None]]:
        """Fetch option chain snapshots including quotes and delta."""
        contract_type = None
        if option_right is not None:
            contract_type = (
                ContractType.CALL if option_right is OptionRight.CALL else ContractType.PUT
            )
        request = OptionChainRequest(
            underlying_symbol=underlying,
            expiration_date=expiration.isoformat(),
            type=contract_type,
            feed=_options_feed_from_config(self._config.alpaca.data_feed),
        )
        chain = self.options.get_option_chain(request)
        snapshots: list[tuple[OptionContract, OptionQuote | None, float | None]] = []
        for symbol, snapshot in chain.items():
            quote = None
            if snapshot.latest_quote is not None:
                latest_quote = snapshot.latest_quote
                quote = OptionQuote(
                    symbol=symbol,
                    timestamp=latest_quote.timestamp.astimezone(UTC),
                    bid_price=float(latest_quote.bid_price),
                    ask_price=float(latest_quote.ask_price),
                    bid_size=int(latest_quote.bid_size),
                    ask_size=int(latest_quote.ask_size),
                )

            right = OptionRight.CALL if symbol[-9] == "C" else OptionRight.PUT
            contract = OptionContract(
                symbol=symbol,
                underlying=underlying,
                expiration=expiration.isoformat(),
                strike=_extract_strike(symbol),
                right=right,
                delta=snapshot.greeks.delta if snapshot.greeks else None,
                volume=int(snapshot.latest_trade.size) if snapshot.latest_trade else None,
            )
            snapshots.append((contract, quote, snapshot.implied_volatility))
        return snapshots

    def fetch_option_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        timeframe: TimeFrame = TimeFrame.Minute,
    ) -> list[Candle]:
        """Fetch historical option bars for a specific contract."""
        request = OptionBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=timeframe,
            start=ensure_utc(start),
            end=ensure_utc(end),
        )
        result = self.options.get_option_bars(request)
        symbol_bars = result.data.get(symbol, [])
        candles: list[Candle] = []
        for bar in symbol_bars:
            candles.append(
                Candle(
                    symbol=symbol,
                    timestamp=bar.timestamp.astimezone(UTC),
                    open=float(bar.open),
                    high=float(bar.high),
                    low=float(bar.low),
                    close=float(bar.close),
                    volume=float(bar.volume),
                )
            )
        return candles

    def list_trading_days(self, start_date: date, end_date: date) -> tuple[date, ...]:
        """Return the exchange trading days in a closed date range."""
        calendars = self.trading.get_calendar(GetCalendarRequest(start=start_date, end=end_date))
        return tuple(item.date for item in calendars)

    def submit_limit_order(
        self,
        symbol: str,
        quantity: int,
        limit_price: float,
        action: str,
        dry_run: bool = True,
    ) -> AlpacaOrderPreview:
        """Submit or preview a single-leg option limit order."""
        if action == "buy_to_open":
            side = OrderSide.BUY
            intent = PositionIntent.BUY_TO_OPEN
        elif action == "sell_to_close":
            side = OrderSide.SELL
            intent = PositionIntent.SELL_TO_CLOSE
        else:
            raise ValueError(f"Unsupported action: {action}")

        request = LimitOrderRequest(
            symbol=symbol,
            qty=quantity,
            side=side,
            time_in_force=TimeInForce.DAY,
            limit_price=limit_price,
            position_intent=intent,
        )
        if dry_run:
            return AlpacaOrderPreview(
                id="dry-run",
                symbol=symbol,
                qty=float(quantity),
                side=side.value,
                limit_price=limit_price,
                status="preview",
            )

        order = self.trading.submit_order(request)
        return AlpacaOrderPreview(
            id=str(order.id),
            symbol=order.symbol,
            qty=float(order.qty),
            side=order.side.value,
            limit_price=float(order.limit_price) if order.limit_price else None,
            status=order.status.value,
        )

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        """Fetch one order by id for reconciliation."""
        order = self.trading.get_order_by_id(order_id)
        return AlpacaOrderStatus(
            id=str(order.id),
            symbol=str(order.symbol),
            qty=float(order.qty or 0),
            filled_qty=float(order.filled_qty or 0),
            side=order.side.value if order.side is not None else "",
            limit_price=float(order.limit_price) if order.limit_price else None,
            status=order.status.value,
            filled_avg_price=float(order.filled_avg_price) if order.filled_avg_price else None,
            submitted_at=order.submitted_at.astimezone(UTC) if order.submitted_at else None,
            filled_at=order.filled_at.astimezone(UTC) if order.filled_at else None,
            replaced_at=order.replaced_at.astimezone(UTC) if order.replaced_at else None,
            replaced_by=str(order.replaced_by) if getattr(order, "replaced_by", None) else None,
            replaces=str(order.replaces) if getattr(order, "replaces", None) else None,
        )

    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        """Fetch the broker's current open position for one symbol."""
        try:
            position = self.trading.get_open_position(symbol)
        except APIError as exc:
            if exc.status_code == 404:
                return None
            raise
        return AlpacaPositionStatus(
            symbol=position.symbol,
            qty=float(position.qty or 0),
            qty_available=float(position.qty_available or position.qty or 0),
            side=position.side.value if position.side is not None else "",
            avg_entry_price=float(position.avg_entry_price)
            if position.avg_entry_price is not None
            else None,
        )

    def replace_order(
        self,
        order_id: str,
        *,
        quantity: int,
        limit_price: float,
    ) -> AlpacaOrderPreview:
        """Replace one live option order by id."""
        request = ReplaceOrderRequest(
            qty=quantity,
            limit_price=limit_price,
            time_in_force=TimeInForce.DAY,
        )
        order = self.trading.replace_order_by_id(order_id, request)
        return AlpacaOrderPreview(
            id=str(order.id),
            symbol=order.symbol,
            qty=float(order.qty),
            side=order.side.value,
            limit_price=float(order.limit_price) if order.limit_price else None,
            status=order.status.value,
        )

    def cancel_order(self, order_id: str) -> None:
        """Cancel one order by id."""
        self.trading.cancel_order_by_id(order_id)

    def create_stock_stream(
        self,
        *,
        test_mode: bool = False,
        url_override: str | None = None,
    ) -> StockDataStream:
        """Create the stock data stream."""
        return StockDataStream(
            api_key=self._config.alpaca.key,
            secret_key=self._config.alpaca.secret,
            feed=DataFeed.IEX,
            url_override=url_override,
        )

    def create_option_stream(self) -> OptionDataStream:
        """Create the option data stream."""
        return OptionDataStream(
            api_key=self._config.alpaca.key,
            secret_key=self._config.alpaca.secret,
            feed=_options_feed_from_config(self._config.alpaca.data_feed),
        )

    def create_trading_stream(self) -> TradingStream:
        """Create the trade update stream."""
        return TradingStream(
            api_key=self._config.alpaca.key,
            secret_key=self._config.alpaca.secret,
            paper=self._config.alpaca.paper,
        )


def _extract_strike(symbol: str) -> float:
    """Parse OCC-style strikes from an option symbol."""
    raw = symbol[-8:]
    return int(raw) / 1000.0


def _options_feed_from_config(feed_name: str) -> OptionsFeed:
    """Normalize the configured Alpaca option feed name."""
    normalized = feed_name.strip().lower()
    if normalized == "opra":
        return OptionsFeed.OPRA
    return OptionsFeed.INDICATIVE


def build_option_symbol(
    underlying: str,
    expiration: date,
    right: OptionRight,
    strike: float,
) -> str:
    """Build an OCC-style option symbol for Alpaca historical queries."""
    expiration_code = expiration.strftime("%y%m%d")
    right_code = "C" if right is OptionRight.CALL else "P"
    strike_code = f"{int(round(strike * 1000)):08d}"
    return f"{underlying}{expiration_code}{right_code}{strike_code}"
