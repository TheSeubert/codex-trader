"""Pure domain models shared across live and replay runtimes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from codex_trader.utils.time import market_date_key


class OptionRight(StrEnum):
    """Supported option directions."""

    CALL = "call"
    PUT = "put"


class Bias(StrEnum):
    """Directional trade-plan bias."""

    BULLISH = "bullish"
    NEUTRAL = "neutral"
    BEARISH = "bearish"


class OrderAction(StrEnum):
    """Supported trading actions."""

    BUY_TO_OPEN = "buy_to_open"
    SELL_TO_CLOSE = "sell_to_close"


@dataclass(frozen=True)
class Candle:
    """A single OHLCV bar."""

    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class OptionContract:
    """A contract candidate for live monitoring or replay."""

    symbol: str
    underlying: str
    expiration: str
    strike: float
    right: OptionRight
    delta: float | None = None
    open_interest: int | None = None
    volume: int | None = None


@dataclass(frozen=True)
class OptionQuote:
    """Best bid/ask quote for an option contract."""

    symbol: str
    timestamp: datetime
    bid_price: float
    ask_price: float
    bid_size: int = 0
    ask_size: int = 0

    @property
    def mid_price(self) -> float:
        """Return the midpoint price."""
        return round((self.bid_price + self.ask_price) / 2.0, 4)


@dataclass(frozen=True)
class ScenarioPlan:
    """One scenario inside the daily plan."""

    bias: Bias
    entry_level: float
    stop_level: float
    exit_levels: tuple[float, ...]
    notes: str


@dataclass(frozen=True)
class PlannedLevel:
    """A stored historical level surfaced in a daily plan."""

    price: float
    lower_bound: float
    upper_bound: float
    touch_count: int
    kind: str
    strength: float
    first_seen_utc: str
    last_seen_utc: str
    significance: str


@dataclass(frozen=True)
class DailyTradePlan:
    """A per-symbol trading plan with three directional scenarios."""

    symbol: str
    market_date: str
    estimated_open_price: float
    scenarios: dict[Bias, ScenarioPlan]
    levels_in_play: tuple[PlannedLevel, ...]
    context_notes: str


@dataclass(frozen=True)
class EntrySignal:
    """A generated entry signal for a specific contract."""

    contract: OptionContract
    generated_at: datetime
    bias: Bias
    confidence: float
    premium_target: float
    reason: str

    @property
    def session_key(self) -> str:
        """Return the ET market session for the signal."""
        return market_date_key(self.generated_at)


@dataclass(frozen=True)
class OrderIntent:
    """An instruction to open or close part of a position."""

    action: OrderAction
    symbol: str
    quantity: int
    limit_price: float
    created_at: datetime
    reason: str


@dataclass(frozen=True)
class Fill:
    """A simulated or live execution."""

    symbol: str
    quantity: int
    price: float
    timestamp: datetime
    action: OrderAction
    reason: str


@dataclass
class ManagedPosition:
    """Stateful option position shared by live and replay execution."""

    contract: OptionContract
    opened_at: datetime
    quantity: int
    entry_price: float
    stop_price: float
    take_profit_levels: tuple[float, ...]
    closed_quantity: int = 0
    realized_pnl: float = 0.0
    stop_at_break_even: bool = False
    runner_mode: bool = False
    stop_grace_until: datetime | None = None
    event_log: list[str] = field(default_factory=list)

    @property
    def open_quantity(self) -> int:
        """Return the remaining open quantity."""
        return self.quantity - self.closed_quantity

    @property
    def break_even_price(self) -> float:
        """Return the position break-even price."""
        return self.entry_price

    def register_fill(self, fill: Fill) -> None:
        """Apply a closing fill to the position."""
        self.closed_quantity += fill.quantity
        pnl_per_contract = (fill.price - self.entry_price) * 100
        self.realized_pnl += pnl_per_contract * fill.quantity
        message = (
            f"{fill.timestamp.isoformat()} {fill.action} "
            f"{fill.quantity} @ {fill.price:.2f}: {fill.reason}"
        )
        self.event_log.append(message)


@dataclass(frozen=True)
class ReplayResult:
    """Summary of a replay run."""

    symbol: str
    trades: int
    wins: int
    losses: int
    realized_pnl: float
    average_pnl: float
    max_win: float
    max_loss: float
