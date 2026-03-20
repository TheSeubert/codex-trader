"""Historical and snapshot ingestion services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from codex_trader.adapters.alpaca.client import AlpacaGateway, build_option_symbol
from codex_trader.domain.models import Candle, OptionContract, OptionRight
from codex_trader.storage.repository import TradingRepository
from codex_trader.utils.time import session_bounds_utc


@dataclass(frozen=True)
class SessionSeedResult:
    """Summary of one stored intraday dataset."""

    underlying: str
    session_date: date
    underlying_bars: int
    option_contracts: int
    option_bars: int


@dataclass(frozen=True)
class RangeSeedResult:
    """Summary of a multi-session backfill."""

    sessions: tuple[SessionSeedResult, ...]

    @property
    def underlying_bars(self) -> int:
        return sum(item.underlying_bars for item in self.sessions)

    @property
    def option_contracts(self) -> int:
        return sum(item.option_contracts for item in self.sessions)

    @property
    def option_bars(self) -> int:
        return sum(item.option_bars for item in self.sessions)


class IngestionService:
    """Seed SQLite with underlying bars and option chain snapshots."""

    def __init__(
        self,
        gateway: AlpacaGateway,
        repository: TradingRepository,
    ) -> None:
        self._gateway = gateway
        self._repository = repository

    def seed_underlying_bars(self, symbol: str, lookback_days: int = 5) -> int:
        """Fetch and store recent minute bars."""
        end = datetime.now(tz=UTC)
        start = end - timedelta(days=lookback_days)
        return self.seed_underlying_range(symbol=symbol, start=start, end=end)

    def seed_underlying_range(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> int:
        """Fetch and store minute bars for an arbitrary UTC range."""
        candles = self._gateway.fetch_stock_bars(symbol=symbol, start=start, end=end)
        payload = [
            {
                "timestamp_utc": candle.timestamp.isoformat(),
                "open": candle.open,
                "high": candle.high,
                "low": candle.low,
                "close": candle.close,
                "volume": candle.volume,
            }
            for candle in candles
        ]
        self._repository.save_underlying_bars(symbol=symbol, timeframe="1Min", bars=payload)
        return len(payload)

    def seed_underlying_session_range(
        self,
        underlying: str,
        start_date: date,
        end_date: date,
    ) -> int:
        """Seed stored underlying minute bars for each market session in a date range."""
        inserted = 0
        for session_day in self._gateway.list_trading_days(
            start_date=start_date,
            end_date=end_date,
        ):
            session_start, session_end = session_bounds_utc(session_day)
            inserted += self.seed_underlying_range(
                symbol=underlying,
                start=session_start,
                end=session_end,
            )
        return inserted

    def seed_option_chain(self, underlying: str, expiration: date) -> int:
        """Fetch and store option chain snapshots for a single expiration."""
        snapshots = self._gateway.fetch_option_chain(underlying=underlying, expiration=expiration)
        snapshot_time = datetime.now(tz=UTC)
        for contract, quote, implied_volatility in snapshots:
            self._repository.save_option_chain_snapshot(
                snapshot_time=snapshot_time,
                contract=contract,
                quote=quote,
                implied_volatility=implied_volatility,
            )
        return len(snapshots)

    def seed_session_dataset(
        self,
        underlying: str,
        session_date: date,
        strike_distance: int = 5,
    ) -> SessionSeedResult:
        """Store one ET trading session of underlying and nearby 0DTE option bars."""
        session_start, session_end = session_bounds_utc(session_date)
        stock_bars = self._gateway.fetch_stock_bars(
            symbol=underlying,
            start=session_start,
            end=session_end,
        )
        if not stock_bars:
            raise ValueError(f"No underlying bars returned for {underlying} on {session_date}.")

        self._repository.save_underlying_bars(
            symbol=underlying,
            timeframe="1Min",
            bars=[
                {
                    "timestamp_utc": candle.timestamp.isoformat(),
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume,
                }
                for candle in stock_bars
            ],
        )

        strike_candidates = _build_strike_candidates(stock_bars, strike_distance)
        option_contracts = 0
        option_bars = 0
        for option_right in (OptionRight.CALL, OptionRight.PUT):
            for strike in strike_candidates:
                symbol = build_option_symbol(
                    underlying=underlying,
                    expiration=session_date,
                    right=option_right,
                    strike=float(strike),
                )
                bars = self._gateway.fetch_option_bars(
                    symbol=symbol,
                    start=session_start,
                    end=session_end,
                )
                if not bars:
                    continue

                self._repository.save_option_bars(
                    contract=OptionContract(
                        symbol=symbol,
                        underlying=underlying,
                        expiration=session_date.isoformat(),
                        strike=float(strike),
                        right=option_right,
                    ),
                    timeframe="1Min",
                    bars=bars,
                )
                option_contracts += 1
                option_bars += len(bars)

        return SessionSeedResult(
            underlying=underlying,
            session_date=session_date,
            underlying_bars=len(stock_bars),
            option_contracts=option_contracts,
            option_bars=option_bars,
        )

    def seed_date_range(
        self,
        underlying: str,
        start_date: date,
        end_date: date,
        strike_distance: int = 5,
    ) -> RangeSeedResult:
        """Seed all market sessions in a date range for one underlying."""
        session_results: list[SessionSeedResult] = []
        for session_day in self._gateway.list_trading_days(
            start_date=start_date,
            end_date=end_date,
        ):
            session_results.append(
                self.seed_session_dataset(
                    underlying=underlying,
                    session_date=session_day,
                    strike_distance=strike_distance,
                )
            )
        return RangeSeedResult(sessions=tuple(session_results))


def _build_strike_candidates(candles: list[Candle], strike_distance: int) -> list[int]:
    """Build a contiguous strike range that covers the session price path."""
    if strike_distance < 0:
        raise ValueError("strike_distance must be non-negative")

    session_low = min(candle.low for candle in candles)
    session_high = max(candle.high for candle in candles)
    first_strike = round(session_low) - strike_distance
    last_strike = round(session_high) + strike_distance
    return list(range(first_strike, last_strike + 1))
