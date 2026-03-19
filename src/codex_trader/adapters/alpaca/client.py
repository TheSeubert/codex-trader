"""Thin Alpaca SDK wrapper used by CLI and services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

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
        clock = self.trading.get_clock()
        return {
            "account_status": str(account.status),
            "buying_power": str(account.buying_power),
            "trading_blocked": bool(account.trading_blocked),
            "options_approved_level": str(getattr(account, "options_approved_level", "")),
            "options_trading_level": str(getattr(account, "options_trading_level", "")),
            "clock_open": bool(clock.is_open),
            "clock_timestamp_et": to_market_time(clock.timestamp).isoformat(),
        }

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
            feed=OptionsFeed.INDICATIVE,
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

    def create_stock_stream(self) -> StockDataStream:
        """Create the stock data stream."""
        return StockDataStream(
            api_key=self._config.alpaca.key,
            secret_key=self._config.alpaca.secret,
            feed=DataFeed.IEX,
        )

    def create_option_stream(self) -> OptionDataStream:
        """Create the option data stream."""
        return OptionDataStream(
            api_key=self._config.alpaca.key,
            secret_key=self._config.alpaca.secret,
            feed=OptionsFeed.INDICATIVE,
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
