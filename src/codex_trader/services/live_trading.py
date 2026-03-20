"""Live paper-trading service using the shared selector and position engine."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from uuid import uuid4

from codex_trader.adapters.alpaca.client import (
    AlpacaMarketClock,
    AlpacaOrderStatus,
    AlpacaPositionStatus,
    build_option_symbol,
)
from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import (
    Bias,
    EntrySignal,
    Fill,
    ManagedPosition,
    OptionContract,
    OptionQuote,
    OptionRight,
    OrderAction,
)
from codex_trader.domain.positions import PositionManager
from codex_trader.domain.risk import DailyRiskManager
from codex_trader.services.backtest import _determine_quantity
from codex_trader.services.planning import PlanningService
from codex_trader.services.portfolio_backtest import (
    SETUPS,
    PortfolioCandidate,
    PortfolioSelectorConfig,
    _effective_stop_factor,
    _find_candidate,
    _score_candidate,
    _stop_grace_minutes_for_candidate,
)
from codex_trader.services.stream_smoke import (
    OptionStreamProtocol,
    TradingStreamProtocol,
    _StreamRunner,
)
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import DetectedLevel, build_level_book
from codex_trader.utils.options import format_option_symbol
from codex_trader.utils.time import ensure_utc, session_bounds_utc, to_market_time

FINAL_ORDER_STATUSES = {"filled", "canceled", "expired", "rejected"}
WORKING_ORDER_ACK_STATUSES = {"accepted", "new", "partially_filled", "pending_new"}
WORKING_ORDER_REPRICE_STATUSES = {"accepted", "new", "partially_filled"}
QUOTE_STALE_SECONDS = 0.5
URGENT_QUOTE_STALE_SECONDS = 0.25
NORMAL_EXIT_REPRICE_SECONDS = 1.0
URGENT_EXIT_REPRICE_SECONDS = 0.35
FINAL_EXIT_REPRICE_SECONDS = 1.5
LOGGER = logging.getLogger("codex_trader.live_engine")


class LiveGatewayProtocol(Protocol):
    """Gateway surface needed by the live trading service."""

    def get_market_clock(self) -> AlpacaMarketClock:
        """Fetch the broker market clock."""

    def fetch_stock_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list:
        """Fetch stock bars."""

    def fetch_option_chain(
        self,
        underlying: str,
        expiration: date,
        option_right: OptionRight | None = None,
    ) -> list[tuple[OptionContract, OptionQuote | None, float | None]]:
        """Fetch option chain snapshots."""

    def submit_limit_order(
        self,
        symbol: str,
        quantity: int,
        limit_price: float,
        action: str,
        dry_run: bool = True,
    ) -> Any:
        """Submit one option order."""

    def get_order(self, order_id: str) -> AlpacaOrderStatus:
        """Fetch one order for reconciliation."""

    def get_open_position(self, symbol: str) -> AlpacaPositionStatus | None:
        """Fetch the broker's current open position for one symbol."""

    def cancel_order(self, order_id: str) -> None:
        """Cancel one order."""

    def replace_order(
        self,
        order_id: str,
        *,
        quantity: int,
        limit_price: float,
    ) -> Any:
        """Replace one live order."""

    def create_option_stream(self) -> OptionStreamProtocol:
        """Create the option stream."""

    def create_trading_stream(self) -> TradingStreamProtocol:
        """Create the trading stream."""


@dataclass(frozen=True)
class LiveTradingConfig:
    """Runtime configuration for the live trading engine."""

    underlyings: tuple[str, ...]
    submit_orders: bool = False
    daemon_mode: bool = True
    start_before_open: bool = True
    wait_for_candidate_seconds: float = 0.0
    candidate_poll_seconds: float = 30.0
    entry_fill_timeout_seconds: float = 30.0
    manage_position_seconds: float = 300.0
    close_position_on_shutdown: bool = True
    max_runtime_seconds: float | None = None
    observe_only_after_limits: bool = True


@dataclass(frozen=True)
class LiveSelection:
    """A resolved live entry selection before order submission."""

    candidate: PortfolioCandidate
    contract: OptionContract
    entry_limit_price: float
    quantity: int
    stop_price: float
    selection_score: float


@dataclass(frozen=True)
class LiveTradingResult:
    """Structured result for one live-trading engine run."""

    session_id: str
    started_at: datetime
    finished_at: datetime
    status: str
    detail: str
    selection: LiveSelection | None = None
    entry_order_id: str | None = None
    exit_order_ids: tuple[str, ...] = ()
    realized_pnl: float = 0.0
    trades_completed: int = 0
    previews_seen: int = 0


@dataclass(frozen=True)
class _LiveSessionWindow:
    session_date: date
    market_open_at: datetime
    market_close_at: datetime


@dataclass(frozen=True)
class _DailyLimitState:
    code: str
    message: str
    event_type: str


@dataclass
class _ObservedTradeUpdate:
    order_id: str
    symbol: str
    event: str
    status: str
    quantity: int
    price: float | None
    timestamp: datetime
    position_qty: int | None = None
    replaced_by_order_id: str | None = None
    replaces_order_id: str | None = None
    replaced_at: datetime | None = None


@dataclass
class _TrackedOrder:
    action: str
    reason: str
    submitted_at: datetime
    confirmed_at: datetime | None = None
    replace_attempts: int = 0


@dataclass
class _WorkingExitOrder:
    order_id: str
    symbol: str
    reason: str
    submitted_at: datetime
    limit_price: float
    last_filled_qty: int = 0
    last_trade_update_at: datetime | None = None


class _OrderRegistry:
    def __init__(self) -> None:
        self._tracked: dict[str, _TrackedOrder] = {}

    def register(
        self,
        *,
        order_id: str,
        action: str,
        reason: str,
        submitted_at: datetime,
        replace_attempts: int = 0,
    ) -> None:
        self._tracked[order_id] = _TrackedOrder(
            action=action,
            reason=reason,
            submitted_at=submitted_at,
            replace_attempts=replace_attempts,
        )

    def metadata(self, order_id: str) -> _TrackedOrder | None:
        return self._tracked.get(order_id)


class _TradeUpdateState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest_by_order: dict[str, _ObservedTradeUpdate] = {}

    def record(self, update: _ObservedTradeUpdate) -> None:
        with self._lock:
            self._latest_by_order[update.order_id] = update

    def latest(self, order_id: str) -> _ObservedTradeUpdate | None:
        with self._lock:
            return self._latest_by_order.get(order_id)


class _QuoteState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest_quote: OptionQuote | None = None

    def record(self, quote: OptionQuote) -> None:
        with self._lock:
            self._latest_quote = quote

    def latest(self) -> OptionQuote | None:
        with self._lock:
            return self._latest_quote


class LiveTradingService:
    """Run a bounded live paper-trading loop with entry and exit reconciliation."""

    def __init__(
        self,
        gateway: LiveGatewayProtocol,
        repository: TradingRepository,
        risk: RiskConfig,
        selector_config: PortfolioSelectorConfig | None = None,
    ) -> None:
        self._gateway = gateway
        self._repository = repository
        self._risk = risk
        self._selector_config = selector_config or PortfolioSelectorConfig()
        self._positions = PositionManager(risk)
        self._daily_risk = DailyRiskManager(risk)

    def run(self, config: LiveTradingConfig) -> LiveTradingResult:
        """Run the live engine in daemon or one-shot mode."""
        started_at = datetime.now(tz=UTC)
        session_id = uuid4().hex
        session_window = self._resolve_session_window(config)
        self._save_session(
            session_id=session_id,
            session_date=session_window.session_date,
            started_at=started_at,
            finished_at=None,
            selection=None,
            status="starting",
            detail="Initializing live trading engine.",
        )
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type="starting",
            message="Initializing live trading engine.",
            observed_at=started_at,
        )
        now = datetime.now(tz=UTC)
        if now < session_window.market_open_at or (
            session_window.market_close_at - now
        ) > timedelta(seconds=60):
            self._prepare_daily_plans(
                session_id=session_id,
                session_date=session_window.session_date,
                underlyings=config.underlyings,
            )

        if config.daemon_mode:
            return self._run_daemon(
                config=config,
                session_id=session_id,
                started_at=started_at,
                session_window=session_window,
            )
        return self._run_one_shot(
            config=config,
            session_id=session_id,
            started_at=started_at,
            session_date=session_window.session_date,
        )

    def _run_one_shot(
        self,
        *,
        config: LiveTradingConfig,
        session_id: str,
        started_at: datetime,
        session_date: date,
    ) -> LiveTradingResult:
        """Run a single candidate scan and one optional trade lifecycle."""
        selection = self._wait_for_selection(config=config, session_date=session_date)
        if selection is None:
            finished_at = datetime.now(tz=UTC)
            result = LiveTradingResult(
                session_id=session_id,
                started_at=started_at,
                finished_at=finished_at,
                status="no_candidate",
                detail=(
                    "No live candidate qualified during the requested watch window. "
                    "This often happens before the 10:18 ET entry window."
                ),
            )
            self._save_session(
                session_id=session_id,
                session_date=session_date,
                started_at=started_at,
                finished_at=finished_at,
                selection=None,
                status=result.status,
                detail=result.detail,
            )
            return result

        result = self._execute_selection(
            config=config,
            session_id=session_id,
            started_at=started_at,
            session_date=session_date,
            selection=selection,
        )
        self._save_session(
            session_id=session_id,
            session_date=session_date,
            started_at=started_at,
            finished_at=result.finished_at,
            selection=selection,
            status=result.status,
            detail=result.detail,
        )
        return result

    def _run_daemon(
        self,
        *,
        config: LiveTradingConfig,
        session_id: str,
        started_at: datetime,
        session_window: _LiveSessionWindow,
    ) -> LiveTradingResult:
        """Keep the engine resident through the target market session."""
        deadline = None
        if config.max_runtime_seconds is not None:
            deadline = started_at + timedelta(seconds=max(config.max_runtime_seconds, 0.0))

        seen_candidates: set[tuple[str, str, str, datetime]] = set()
        last_selection: LiveSelection | None = None
        last_entry_order_id: str | None = None
        exit_order_ids: list[str] = []
        realized_pnl = 0.0
        previews_seen = 0
        last_status: tuple[str, str] | None = None
        observe_only_limit: _DailyLimitState | None = None

        while True:
            now = datetime.now(tz=UTC)
            if deadline is not None and now >= deadline:
                if observe_only_limit is None:
                    status = "runtime_limit"
                    detail = self._daemon_detail(
                        base_detail="Live engine reached the configured runtime limit.",
                        realized_pnl=realized_pnl,
                        previews_seen=previews_seen,
                    )
                else:
                    status = "runtime_limit_observe_only"
                    detail = self._daemon_detail(
                        base_detail=(
                            "Observe-only mode stayed active until the configured runtime "
                            f"limit after {observe_only_limit.message.lower()}."
                        ),
                        realized_pnl=realized_pnl,
                        previews_seen=previews_seen,
                    )
                return self._finalize_daemon_result(
                    session_id=session_id,
                    started_at=started_at,
                    session_date=session_window.session_date,
                    finished_at=now,
                    status=status,
                    detail=detail,
                    selection=last_selection,
                    entry_order_id=last_entry_order_id,
                    exit_order_ids=tuple(exit_order_ids),
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                )

            if now < session_window.market_open_at:
                status = "waiting_market_open"
                detail = (
                    "Waiting for market open at "
                    f"{to_market_time(session_window.market_open_at).isoformat()}."
                )
                last_status = self._update_session_status(
                    session_id=session_id,
                    session_date=session_window.session_date,
                    started_at=started_at,
                    selection=None,
                    status=status,
                    detail=detail,
                    last_status=last_status,
                )
                time.sleep(self._session_sleep_seconds(now, session_window.market_open_at, config))
                continue

            if now >= session_window.market_close_at:
                if observe_only_limit is None:
                    status = "market_closed"
                    detail = self._daemon_detail(
                        base_detail="Live engine watched through market close.",
                        realized_pnl=realized_pnl,
                        previews_seen=previews_seen,
                    )
                else:
                    status = "market_closed_observe_only"
                    detail = self._daemon_detail(
                        base_detail=(
                            "Observe-only mode stayed active through market close after "
                            f"{observe_only_limit.message.lower()}."
                        ),
                        realized_pnl=realized_pnl,
                        previews_seen=previews_seen,
                    )
                return self._finalize_daemon_result(
                    session_id=session_id,
                    started_at=started_at,
                    session_date=session_window.session_date,
                    finished_at=now,
                    status=status,
                    detail=detail,
                    selection=last_selection,
                    entry_order_id=last_entry_order_id,
                    exit_order_ids=tuple(exit_order_ids),
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                )

            limit_state = self._current_daily_limit()
            if limit_state is not None:
                if config.observe_only_after_limits:
                    if observe_only_limit is None:
                        observe_only_limit = limit_state
                        detail = self._daemon_detail(
                            base_detail=(f"Observe-only mode after {limit_state.message.lower()}."),
                            realized_pnl=realized_pnl,
                            previews_seen=previews_seen,
                        )
                        last_status = self._update_session_status(
                            session_id=session_id,
                            session_date=session_window.session_date,
                            started_at=started_at,
                            selection=last_selection,
                            status=limit_state.code,
                            detail=detail,
                            last_status=last_status,
                        )
                        self._record_session_event(
                            session_id=session_id,
                            level="INFO",
                            event_type=limit_state.event_type,
                            message=detail,
                        )
                    time.sleep(
                        self._session_sleep_seconds(
                            now,
                            session_window.market_close_at,
                            config,
                        )
                    )
                    continue

                detail = self._daemon_detail(
                    base_detail=limit_state.message,
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                )
                return self._finalize_daemon_result(
                    session_id=session_id,
                    started_at=started_at,
                    session_date=session_window.session_date,
                    finished_at=now,
                    status=limit_state.code,
                    detail=detail,
                    selection=last_selection,
                    entry_order_id=last_entry_order_id,
                    exit_order_ids=tuple(exit_order_ids),
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                )

            last_status = self._update_session_status(
                session_id=session_id,
                session_date=session_window.session_date,
                started_at=started_at,
                selection=last_selection,
                status="watching",
                detail=self._daemon_detail(
                    base_detail="Live engine is evaluating candidates during market hours.",
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                ),
                last_status=last_status,
            )
            selection = self.build_live_selection(
                underlyings=config.underlyings,
                session_date=session_window.session_date,
                excluded_candidates=seen_candidates,
            )
            if selection is None:
                time.sleep(max(config.candidate_poll_seconds, 1.0))
                continue

            seen_candidates.add(_selection_key(selection))
            selection_result = self._execute_selection(
                config=config,
                session_id=session_id,
                started_at=started_at,
                session_date=session_window.session_date,
                selection=selection,
            )
            last_selection = selection
            last_entry_order_id = selection_result.entry_order_id or last_entry_order_id
            exit_order_ids.extend(selection_result.exit_order_ids)
            realized_pnl = round(realized_pnl + selection_result.realized_pnl, 2)
            if selection_result.status == "preview":
                previews_seen += 1
            if selection_result.status == "shutdown_close_unavailable":
                return self._finalize_daemon_result(
                    session_id=session_id,
                    started_at=started_at,
                    session_date=session_window.session_date,
                    finished_at=selection_result.finished_at,
                    status=selection_result.status,
                    detail=self._daemon_detail(
                        base_detail=selection_result.detail,
                        realized_pnl=realized_pnl,
                        previews_seen=previews_seen,
                    ),
                    selection=selection,
                    entry_order_id=last_entry_order_id,
                    exit_order_ids=tuple(exit_order_ids),
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                )
            last_status = self._update_session_status(
                session_id=session_id,
                session_date=session_window.session_date,
                started_at=started_at,
                selection=selection,
                status="watching",
                detail=self._daemon_detail(
                    base_detail=selection_result.detail,
                    realized_pnl=realized_pnl,
                    previews_seen=previews_seen,
                ),
                last_status=last_status,
            )
            self._record_session_event(
                session_id=session_id,
                level="INFO",
                event_type="trade_completed",
                message=selection_result.detail,
            )

    def _execute_selection(
        self,
        *,
        config: LiveTradingConfig,
        session_id: str,
        started_at: datetime,
        session_date: date,
        selection: LiveSelection,
    ) -> LiveTradingResult:
        """Preview or execute one selected live trade."""
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type="trade_selected",
            message=(
                f"Selected {format_option_symbol(selection.contract.symbol)} x{selection.quantity} "
                f"entry_limit={selection.entry_limit_price:.2f} "
                f"reason={selection.candidate.reason}"
            ),
        )

        try:
            entry_preview = self._gateway.submit_limit_order(
                symbol=selection.contract.symbol,
                quantity=selection.quantity,
                limit_price=selection.entry_limit_price,
                action=OrderAction.BUY_TO_OPEN.value,
                dry_run=not config.submit_orders,
            )
        except Exception as exc:  # noqa: BLE001
            self._record_session_event(
                session_id=session_id,
                level="ERROR",
                event_type="entry_order_rejected",
                message=(
                    "Entry order rejected for "
                    f"{format_option_symbol(selection.contract.symbol)}: {exc}"
                ),
            )
            finished_at = datetime.now(tz=UTC)
            return LiveTradingResult(
                session_id=session_id,
                started_at=started_at,
                finished_at=finished_at,
                status="entry_order_rejected",
                detail=(
                    "Entry order rejected for "
                    f"{format_option_symbol(selection.contract.symbol)}: {exc}"
                ),
                selection=selection,
            )
        self._save_live_order_from_broker(
            session_id=session_id,
            order=entry_preview,
            action=OrderAction.BUY_TO_OPEN.value,
            submitted_at=started_at,
            reason=selection.candidate.reason,
        )
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type="trade_submitted",
            message=(
                f"TRADE submitted {format_option_symbol(selection.contract.symbol)} "
                f"x{selection.quantity} "
                f"limit={selection.entry_limit_price:.2f} order_id={entry_preview.id}"
            ),
        )

        trade_updates = _TradeUpdateState()
        order_registry = _OrderRegistry()
        order_registry.register(
            order_id=str(entry_preview.id),
            action=OrderAction.BUY_TO_OPEN.value,
            reason=selection.candidate.reason,
            submitted_at=started_at,
        )
        trading_runner = self._start_trading_stream(
            session_id=session_id,
            trade_updates=trade_updates,
            order_registry=order_registry,
        )
        quote_state = _QuoteState()
        option_runner = self._start_option_stream(selection.contract.symbol, quote_state)

        if not config.submit_orders:
            finished_at = datetime.now(tz=UTC)
            option_runner.stop()
            option_runner.join()
            return LiveTradingResult(
                session_id=session_id,
                started_at=started_at,
                finished_at=finished_at,
                status="preview",
                detail=(
                    f"Previewed {format_option_symbol(selection.contract.symbol)} "
                    f"x{selection.quantity} "
                    f"at {selection.entry_limit_price:.2f}."
                ),
                selection=selection,
                entry_order_id=str(entry_preview.id),
                previews_seen=1,
            )

        try:
            filled_entry = self._wait_for_fill(
                order_id=str(entry_preview.id),
                timeout_seconds=config.entry_fill_timeout_seconds,
                trade_updates=trade_updates,
            )
            if filled_entry is None:
                self._gateway.cancel_order(str(entry_preview.id))
                self._save_canceled_live_order(
                    session_id=session_id,
                    order=entry_preview,
                    action=OrderAction.BUY_TO_OPEN.value,
                    submitted_at=started_at,
                    reason="entry timeout cancel",
                )
                self._record_session_event(
                    session_id=session_id,
                    level="WARNING",
                    event_type="entry_order_canceled",
                    message=f"Canceled entry order {entry_preview.id} after fill timeout.",
                )
                finished_at = datetime.now(tz=UTC)
                result = LiveTradingResult(
                    session_id=session_id,
                    started_at=started_at,
                    finished_at=finished_at,
                    status="entry_unfilled",
                    detail=f"Entry order {entry_preview.id} did not fill before timeout.",
                    selection=selection,
                    entry_order_id=str(entry_preview.id),
                )
                return result

            if 0 < filled_entry.filled_qty < filled_entry.qty:
                self._gateway.cancel_order(str(entry_preview.id))
                reconciled_entry = self._gateway.get_order(str(entry_preview.id))
                if reconciled_entry.filled_qty > 0:
                    filled_entry = reconciled_entry
                self._record_session_event(
                    session_id=session_id,
                    level="WARNING",
                    event_type="entry_order_partially_filled",
                    message=(
                        f"Entry order {entry_preview.id} partially filled "
                        f"qty={int(filled_entry.filled_qty)} of {int(filled_entry.qty)}; "
                        "canceled remaining quantity."
                    ),
                )

            self._save_live_order_from_broker(
                session_id=session_id,
                order=filled_entry,
                action=OrderAction.BUY_TO_OPEN.value,
                submitted_at=started_at,
                reason=selection.candidate.reason,
            )
            self._repository.save_live_fill(
                session_id=session_id,
                order_id=filled_entry.id,
                symbol=filled_entry.symbol,
                action=OrderAction.BUY_TO_OPEN.value,
                quantity=int(filled_entry.filled_qty),
                price=float(filled_entry.filled_avg_price or selection.entry_limit_price),
                filled_at=filled_entry.filled_at or datetime.now(tz=UTC),
                event_type="fill",
                reason="entry fill",
            )
            self._record_session_event(
                session_id=session_id,
                level="INFO",
                event_type="trade_opened",
                message=(
                    f"TRADE filled {format_option_symbol(filled_entry.symbol)} "
                    f"qty={int(filled_entry.filled_qty)} "
                    "price="
                    f"{float(filled_entry.filled_avg_price or selection.entry_limit_price):.2f} "
                    f"reason={selection.candidate.reason}"
                ),
                observed_at=filled_entry.filled_at or datetime.now(tz=UTC),
            )

            position = ManagedPosition(
                contract=selection.contract,
                opened_at=filled_entry.filled_at or datetime.now(tz=UTC),
                quantity=int(filled_entry.filled_qty),
                entry_price=float(filled_entry.filled_avg_price or selection.entry_limit_price),
                stop_price=selection.stop_price,
                take_profit_levels=self._risk.partial_take_profits,
                stop_grace_until=_stop_grace_until_for_selection(
                    selection=selection,
                    opened_at=filled_entry.filled_at or datetime.now(tz=UTC),
                ),
            )
            exit_order_ids: list[str] = []
            working_exit: _WorkingExitOrder | None = None
            last_quote_timestamp: datetime | None = None
            finished_reason = "manage timeout"

            try:
                deadline = datetime.now(tz=UTC) + timedelta(seconds=config.manage_position_seconds)
                while datetime.now(tz=UTC) < deadline:
                    latest_quote = quote_state.latest()
                    if working_exit is not None:
                        previous_order_id = working_exit.order_id
                        position, working_exit = self._reconcile_working_exit_order(
                            session_id=session_id,
                            position=position,
                            working_exit=working_exit,
                            order_registry=order_registry,
                            trade_updates=trade_updates,
                        )
                        if position.open_quantity <= 0:
                            finished_reason = "position closed"
                            break
                        if working_exit is not None:
                            working_exit = self._reprice_working_exit_order(
                                session_id=session_id,
                                working_exit=working_exit,
                                requested_quantity=position.open_quantity,
                                quote=latest_quote,
                                order_registry=order_registry,
                                urgent=False,
                            )
                            if (
                                working_exit is not None
                                and working_exit.order_id != previous_order_id
                            ):
                                exit_order_ids.append(working_exit.order_id)

                    if latest_quote is None or latest_quote.timestamp == last_quote_timestamp:
                        time.sleep(0.25)
                        continue

                    last_quote_timestamp = latest_quote.timestamp
                    if working_exit is not None:
                        continue

                    decision = self._positions.evaluate_quote(position=position, quote=latest_quote)
                    if not decision.intents:
                        continue

                    intent = decision.intents[0]
                    exit_order = self._submit_exit_order(
                        session_id=session_id,
                        symbol=intent.symbol,
                        requested_quantity=intent.quantity,
                        limit_price=intent.limit_price,
                        reason=intent.reason,
                        event_type="exit_order_submitted",
                    )
                    if exit_order is None:
                        continue
                    exit_order_ids.append(str(exit_order.id))
                    order_registry.register(
                        order_id=str(exit_order.id),
                        action=intent.action.value,
                        reason=intent.reason,
                        submitted_at=intent.created_at,
                    )
                    self._save_live_order_from_broker(
                        session_id=session_id,
                        order=exit_order,
                        action=intent.action.value,
                        submitted_at=intent.created_at,
                        reason=intent.reason,
                    )
                    working_exit = _WorkingExitOrder(
                        order_id=str(exit_order.id),
                        symbol=intent.symbol,
                        reason=intent.reason,
                        submitted_at=intent.created_at,
                        limit_price=float(exit_order.limit_price or intent.limit_price),
                    )
            finally:
                pass
            if (
                position.open_quantity > 0
                and config.close_position_on_shutdown
                and working_exit is not None
            ):
                position, working_exit = self._reconcile_working_exit_order(
                    session_id=session_id,
                    position=position,
                    working_exit=working_exit,
                    order_registry=order_registry,
                    trade_updates=trade_updates,
                )
                if working_exit is not None:
                    self._gateway.cancel_order(working_exit.order_id)
                    canceled_order = self._wait_for_order_status(
                        order_id=working_exit.order_id,
                        statuses={"canceled"},
                        timeout_seconds=1.0,
                    )
                    if canceled_order is not None:
                        self._save_canceled_live_order(
                            session_id=session_id,
                            order=canceled_order,
                            action=OrderAction.SELL_TO_CLOSE.value,
                            submitted_at=working_exit.submitted_at,
                            reason="pending exit canceled",
                        )
                    self._record_session_event(
                        session_id=session_id,
                        level="WARNING",
                        event_type="pending_exit_canceled",
                        message=(
                            f"Canceled pending exit order {working_exit.order_id} before "
                            "forced shutdown close."
                        ),
                    )
                    working_exit = None

            shutdown_exit: _WorkingExitOrder | None = None
            if position.open_quantity > 0 and config.close_position_on_shutdown:
                latest_quote = quote_state.latest()
                close_price = _exit_limit_from_quote(
                    quote=latest_quote
                    or OptionQuote(
                        symbol=position.contract.symbol,
                        timestamp=datetime.now(tz=UTC),
                        bid_price=position.entry_price,
                        ask_price=position.entry_price,
                    ),
                    urgent=True,
                    attempts=0,
                    age_seconds=0.0,
                )
                exit_order = self._submit_exit_order(
                    session_id=session_id,
                    symbol=position.contract.symbol,
                    requested_quantity=position.open_quantity,
                    limit_price=close_price,
                    reason="shutdown close",
                    event_type="shutdown_close_submitted",
                )
                if exit_order is None:
                    finished_reason = "shutdown close unavailable"
                else:
                    shutdown_submitted_at = datetime.now(tz=UTC)
                    order_registry.register(
                        order_id=str(exit_order.id),
                        action=OrderAction.SELL_TO_CLOSE.value,
                        reason="shutdown close",
                        submitted_at=shutdown_submitted_at,
                    )
                    self._save_live_order_from_broker(
                        session_id=session_id,
                        order=exit_order,
                        action=OrderAction.SELL_TO_CLOSE.value,
                        submitted_at=shutdown_submitted_at,
                        reason="shutdown close",
                    )
                    exit_order_ids.append(str(exit_order.id))
                    shutdown_exit = _WorkingExitOrder(
                        order_id=str(exit_order.id),
                        symbol=position.contract.symbol,
                        reason="shutdown close",
                        submitted_at=shutdown_submitted_at,
                        limit_price=float(exit_order.limit_price or close_price),
                    )
                    shutdown_deadline = datetime.now(tz=UTC) + timedelta(
                        seconds=max(config.entry_fill_timeout_seconds, 1.0)
                    )
                    while datetime.now(tz=UTC) < shutdown_deadline and position.open_quantity > 0:
                        if shutdown_exit is None:
                            break
                        previous_order_id = shutdown_exit.order_id
                        position, shutdown_exit = self._reconcile_working_exit_order(
                            session_id=session_id,
                            position=position,
                            working_exit=shutdown_exit,
                            order_registry=order_registry,
                            trade_updates=trade_updates,
                        )
                        if position.open_quantity <= 0:
                            finished_reason = "shutdown close"
                            break
                        if shutdown_exit is None:
                            break
                        shutdown_exit = self._reprice_working_exit_order(
                            session_id=session_id,
                            working_exit=shutdown_exit,
                            requested_quantity=position.open_quantity,
                            quote=quote_state.latest(),
                            order_registry=order_registry,
                            urgent=True,
                        )
                        if (
                            shutdown_exit is not None
                            and shutdown_exit.order_id != previous_order_id
                        ):
                            exit_order_ids.append(shutdown_exit.order_id)
                        time.sleep(0.1)
                    if position.open_quantity > 0:
                        broker_open_quantity = self._broker_open_quantity(position.contract.symbol)
                        if broker_open_quantity == 0 and shutdown_exit is not None:
                            position, shutdown_exit = self._reconcile_working_exit_order(
                                session_id=session_id,
                                position=position,
                                working_exit=shutdown_exit,
                                order_registry=order_registry,
                                trade_updates=trade_updates,
                            )
                            broker_open_quantity = self._broker_open_quantity(
                                position.contract.symbol
                            )
                            if position.open_quantity <= 0:
                                finished_reason = "shutdown close"
                        if broker_open_quantity > 0:
                            finished_reason = f"residual open quantity {broker_open_quantity}"
                            self._record_session_event(
                                session_id=session_id,
                                level="ERROR",
                                event_type="residual_position_open",
                                message=(
                                    f"Broker still reports {broker_open_quantity} open "
                                    "contracts for "
                                    f"{format_option_symbol(position.contract.symbol)} "
                                    f"after shutdown close ladder."
                                ),
                            )

            if position.open_quantity > 0 and shutdown_exit is not None:
                final_exit_fill = self._wait_for_fill(
                    order_id=shutdown_exit.order_id,
                    timeout_seconds=0.5,
                    trade_updates=trade_updates,
                )
                if final_exit_fill is not None:
                    new_fill_quantity = max(
                        int(final_exit_fill.filled_qty) - shutdown_exit.last_filled_qty,
                        0,
                    )
                    if new_fill_quantity > 0:
                        position = self._process_exit_fill(
                            session_id=session_id,
                            position=position,
                            exit_fill=final_exit_fill,
                            reason=shutdown_exit.reason,
                            submitted_at=shutdown_exit.submitted_at,
                            filled_quantity=new_fill_quantity,
                        )
                        shutdown_exit.last_filled_qty = int(final_exit_fill.filled_qty)
                    self._save_live_order_from_broker(
                        session_id=session_id,
                        order=final_exit_fill,
                        action=OrderAction.SELL_TO_CLOSE.value,
                        submitted_at=shutdown_exit.submitted_at,
                        reason=shutdown_exit.reason,
                    )
                position, shutdown_exit = self._reconcile_working_exit_order(
                    session_id=session_id,
                    position=position,
                    working_exit=shutdown_exit,
                    order_registry=order_registry,
                    trade_updates=trade_updates,
                )
                if position.open_quantity <= 0:
                    finished_reason = "shutdown close"

            finished_at = datetime.now(tz=UTC)
            result_status = "completed"
            broker_open_quantity = self._broker_open_quantity(position.contract.symbol)
            if position.open_quantity > 0 and finished_reason == "shutdown close unavailable":
                result_status = "shutdown_close_unavailable"
            elif position.open_quantity > 0 or broker_open_quantity > 0:
                result_status = "position_still_open"
            else:
                self._daily_risk.register_trade_close(position.realized_pnl)
            result = LiveTradingResult(
                session_id=session_id,
                started_at=started_at,
                finished_at=finished_at,
                status=result_status,
                detail=finished_reason,
                selection=selection,
                entry_order_id=str(entry_preview.id),
                exit_order_ids=tuple(exit_order_ids),
                realized_pnl=round(position.realized_pnl, 2),
                trades_completed=1,
            )
            return result
        finally:
            option_runner.stop()
            option_runner.join()
            trading_runner.stop()
            trading_runner.join()

    def _wait_for_selection(
        self,
        *,
        config: LiveTradingConfig,
        session_date: date,
    ) -> LiveSelection | None:
        deadline = datetime.now(tz=UTC) + timedelta(seconds=config.wait_for_candidate_seconds)
        while True:
            selection = self.build_live_selection(
                underlyings=config.underlyings,
                session_date=session_date,
            )
            if selection is not None:
                return selection
            if datetime.now(tz=UTC) >= deadline:
                return None
            time.sleep(max(config.candidate_poll_seconds, 1.0))

    def _resolve_session_window(self, config: LiveTradingConfig) -> _LiveSessionWindow:
        """Resolve the target trading session from the broker clock."""
        clock = self._gateway.get_market_clock()
        if clock.is_open:
            session_date = to_market_time(clock.timestamp).date()
        elif config.start_before_open:
            session_date = to_market_time(clock.next_open).date()
        else:
            session_date = to_market_time(clock.timestamp).date()

        session_start, session_end = session_bounds_utc(session_date)
        market_open_at = session_start
        market_close_at = session_end
        if clock.is_open:
            market_close_at = max(
                min(session_end, clock.next_close),
                datetime.now(tz=UTC) + timedelta(seconds=1),
            )
        elif config.start_before_open:
            market_open_at = max(session_start, clock.next_open)

        return _LiveSessionWindow(
            session_date=session_date,
            market_open_at=market_open_at,
            market_close_at=market_close_at,
        )

    def _current_daily_limit(self) -> _DailyLimitState | None:
        """Return the first active daily guardrail, if any."""
        state = self._daily_risk.state
        if abs(min(state.realized_pnl, 0.0)) >= self._risk.max_daily_loss:
            return _DailyLimitState(
                code="daily_loss_limit_reached",
                message="Daily loss limit reached.",
                event_type="daily_loss_limit_reached",
            )
        if state.trades_taken >= self._risk.max_trades_per_day:
            return _DailyLimitState(
                code="daily_trade_cap_reached",
                message="Daily trade cap reached.",
                event_type="daily_trade_cap_reached",
            )
        return None

    def _update_session_status(
        self,
        *,
        session_id: str,
        session_date: date,
        started_at: datetime,
        selection: LiveSelection | None,
        status: str,
        detail: str,
        last_status: tuple[str, str] | None,
    ) -> tuple[str, str]:
        """Persist a daemon heartbeat only when the status payload changes."""
        current_status = (status, detail)
        if current_status == last_status:
            return last_status
        self._save_session(
            session_id=session_id,
            session_date=session_date,
            started_at=started_at,
            finished_at=None,
            selection=selection,
            status=status,
            detail=detail,
        )
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type=status,
            message=detail,
        )
        return current_status

    def _finalize_daemon_result(
        self,
        *,
        session_id: str,
        started_at: datetime,
        session_date: date,
        finished_at: datetime,
        status: str,
        detail: str,
        selection: LiveSelection | None,
        entry_order_id: str | None,
        exit_order_ids: tuple[str, ...],
        realized_pnl: float,
        previews_seen: int,
    ) -> LiveTradingResult:
        """Persist and return the final daemon result."""
        result = LiveTradingResult(
            session_id=session_id,
            started_at=started_at,
            finished_at=finished_at,
            status=status,
            detail=detail,
            selection=selection,
            entry_order_id=entry_order_id,
            exit_order_ids=exit_order_ids,
            realized_pnl=round(realized_pnl, 2),
            trades_completed=self._daily_risk.state.trades_taken,
            previews_seen=previews_seen,
        )
        self._save_session(
            session_id=session_id,
            session_date=session_date,
            started_at=started_at,
            finished_at=finished_at,
            selection=selection,
            status=status,
            detail=detail,
        )
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type=status,
            message=detail,
            observed_at=finished_at,
        )
        return result

    def _record_session_event(
        self,
        *,
        session_id: str,
        level: str,
        event_type: str,
        message: str,
        observed_at: datetime | None = None,
    ) -> None:
        """Write one live-session event to the DB and live-engine log."""
        event_time = observed_at or datetime.now(tz=UTC)
        self._repository.save_live_session_event(
            session_id=session_id,
            observed_at=event_time,
            level=level,
            event_type=event_type,
            message=message,
        )
        LOGGER.log(getattr(logging, level.upper(), logging.INFO), message)

    def _record_trade_realization(
        self,
        *,
        session_id: str,
        position: ManagedPosition,
        fill: Fill,
        prior_realized_pnl: float,
    ) -> None:
        """Record a realized TRADE/TRIM/EXIT event with running P&L."""
        realized_delta = round(position.realized_pnl - prior_realized_pnl, 2)
        event_type = "trade_exit" if position.open_quantity == 0 else "trade_trim"
        label = "EXIT" if position.open_quantity == 0 else "TRIM"
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type=event_type,
            message=(
                f"{label} {format_option_symbol(fill.symbol)} qty={fill.quantity} "
                f"price={fill.price:.2f} "
                f"pnl_delta=${realized_delta:.2f} pnl_total=${position.realized_pnl:.2f} "
                f"remaining_qty={position.open_quantity} reason={fill.reason}"
            ),
            observed_at=fill.timestamp,
        )

    def _save_live_order_from_broker(
        self,
        *,
        session_id: str,
        order: Any,
        action: str,
        submitted_at: datetime,
        reason: str,
    ) -> None:
        """Persist the broker order payload as the source of truth."""
        self._repository.save_live_order(
            session_id=session_id,
            order_id=str(order.id),
            symbol=str(order.symbol),
            action=action,
            quantity=int(float(getattr(order, "filled_qty", 0) or getattr(order, "qty", 0) or 0)),
            limit_price=(
                float(order.limit_price)
                if getattr(order, "limit_price", None) is not None
                else None
            ),
            status=str(order.status),
            submitted_at=getattr(order, "submitted_at", None) or submitted_at,
            filled_at=getattr(order, "filled_at", None),
            filled_avg_price=(
                float(order.filled_avg_price)
                if getattr(order, "filled_avg_price", None) is not None
                else None
            ),
            replaced_at=getattr(order, "replaced_at", None),
            replaced_by_order_id=(
                str(getattr(order, "replaced_by", None))
                if getattr(order, "replaced_by", None) is not None
                else None
            ),
            replaces_order_id=(
                str(getattr(order, "replaces", None))
                if getattr(order, "replaces", None) is not None
                else None
            ),
            reason=reason,
        )

    def _save_canceled_live_order(
        self,
        *,
        session_id: str,
        order: Any,
        action: str,
        submitted_at: datetime,
        reason: str,
    ) -> None:
        """Persist an explicit canceled order state after broker cancellation."""
        self._repository.save_live_order(
            session_id=session_id,
            order_id=str(order.id),
            symbol=str(order.symbol),
            action=action,
            quantity=int(float(getattr(order, "qty", 0) or 0)),
            limit_price=(
                float(order.limit_price)
                if getattr(order, "limit_price", None) is not None
                else None
            ),
            status="canceled",
            submitted_at=getattr(order, "submitted_at", None) or submitted_at,
            reason=reason,
        )

    def _daemon_detail(
        self,
        *,
        base_detail: str,
        realized_pnl: float,
        previews_seen: int,
    ) -> str:
        """Render a short daemon status detail string."""
        return (
            f"{base_detail} trades_completed={self._daily_risk.state.trades_taken} "
            f"previews_seen={previews_seen} realized_pnl=${round(realized_pnl, 2):.2f}"
        )

    def _session_sleep_seconds(
        self,
        now: datetime,
        wake_at: datetime,
        config: LiveTradingConfig,
    ) -> float:
        """Return a bounded daemon sleep interval."""
        remaining = max((wake_at - now).total_seconds(), 1.0)
        return min(max(config.candidate_poll_seconds, 1.0), remaining)

    def _wait_for_exit_quantity(
        self,
        *,
        symbol: str,
        requested_quantity: int,
        timeout_seconds: float = 2.0,
    ) -> int:
        """Wait until the broker reports an available closing quantity."""
        deadline = datetime.now(tz=UTC) + timedelta(seconds=max(timeout_seconds, 0.0))
        while datetime.now(tz=UTC) <= deadline:
            position = self._gateway.get_open_position(symbol)
            if position is not None:
                available = int(max(min(position.qty_available, position.qty), 0))
                if available > 0:
                    return min(requested_quantity, available)
            time.sleep(0.25)
        return 0

    def _submit_exit_order(
        self,
        *,
        session_id: str,
        symbol: str,
        requested_quantity: int,
        limit_price: float,
        reason: str,
        event_type: str,
    ) -> Any | None:
        """Submit one broker-validated exit order without crashing the daemon."""
        available_quantity = self._wait_for_exit_quantity(
            symbol=symbol,
            requested_quantity=requested_quantity,
        )
        if available_quantity <= 0:
            self._record_session_event(
                session_id=session_id,
                level="WARNING",
                event_type="exit_quantity_unavailable",
                message=(
                    "Skipped exit order for "
                    f"{format_option_symbol(symbol)}; broker reported no available quantity "
                    f"for requested close size {requested_quantity}."
                ),
            )
            return None
        if available_quantity < requested_quantity:
            self._record_session_event(
                session_id=session_id,
                level="WARNING",
                event_type="exit_quantity_reduced",
                message=(
                    f"Reduced exit order for {format_option_symbol(symbol)} "
                    f"from {requested_quantity} to "
                    f"{available_quantity} based on broker qty_available."
                ),
            )
        try:
            order = self._gateway.submit_limit_order(
                symbol=symbol,
                quantity=available_quantity,
                limit_price=limit_price,
                action=OrderAction.SELL_TO_CLOSE.value,
                dry_run=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._record_session_event(
                session_id=session_id,
                level="ERROR",
                event_type=event_type,
                message=(
                    f"Exit order rejected for {format_option_symbol(symbol)} ({reason}): {exc}"
                ),
            )
            return None
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type=event_type,
            message=(
                f"EXIT submitted {format_option_symbol(symbol)} qty={available_quantity} "
                f"limit={limit_price:.2f} reason={reason} order_id={order.id}"
            ),
        )
        return order

    def _process_exit_fill(
        self,
        *,
        session_id: str,
        position: ManagedPosition,
        exit_fill: AlpacaOrderStatus,
        reason: str,
        submitted_at: datetime,
        filled_quantity: int | None = None,
    ) -> ManagedPosition:
        """Apply one sell-to-close fill and persist broker artifacts."""
        quantity = filled_quantity if filled_quantity is not None else int(exit_fill.filled_qty)
        if quantity <= 0:
            return position
        prior_realized = position.realized_pnl
        fill = Fill(
            symbol=exit_fill.symbol,
            quantity=quantity,
            price=float(exit_fill.filled_avg_price or exit_fill.limit_price or 0.0),
            timestamp=exit_fill.filled_at or datetime.now(tz=UTC),
            action=OrderAction.SELL_TO_CLOSE,
            reason=reason,
        )
        position = self._positions.apply_fill(position=position, fill=fill)
        self._save_live_order_from_broker(
            session_id=session_id,
            order=exit_fill,
            action=OrderAction.SELL_TO_CLOSE.value,
            submitted_at=submitted_at,
            reason=reason,
        )
        self._repository.save_live_fill(
            session_id=session_id,
            order_id=exit_fill.id,
            symbol=exit_fill.symbol,
            action=OrderAction.SELL_TO_CLOSE.value,
            quantity=quantity,
            price=float(exit_fill.filled_avg_price or exit_fill.limit_price or 0.0),
            filled_at=exit_fill.filled_at or datetime.now(tz=UTC),
            event_type="fill",
            reason=reason,
        )
        self._record_trade_realization(
            session_id=session_id,
            position=position,
            fill=fill,
            prior_realized_pnl=prior_realized,
        )
        return position

    def _reconcile_working_exit_order(
        self,
        *,
        session_id: str,
        position: ManagedPosition,
        working_exit: _WorkingExitOrder,
        order_registry: _OrderRegistry,
        trade_updates: _TradeUpdateState | None = None,
    ) -> tuple[ManagedPosition, _WorkingExitOrder | None]:
        """Apply newly observed broker fills for one working exit order."""
        metadata = order_registry.metadata(working_exit.order_id)
        submitted_at = metadata.submitted_at if metadata is not None else working_exit.submitted_at
        order = self._gateway.get_order(working_exit.order_id)
        self._save_live_order_from_broker(
            session_id=session_id,
            order=order,
            action=OrderAction.SELL_TO_CLOSE.value,
            submitted_at=submitted_at,
            reason=working_exit.reason,
        )
        latest_update = (
            trade_updates.latest(working_exit.order_id) if trade_updates is not None else None
        )
        if (
            latest_update is not None
            and latest_update.timestamp != working_exit.last_trade_update_at
            and latest_update.event in {"partial_fill", "fill"}
            and latest_update.quantity > 0
        ):
            fill_snapshot = AlpacaOrderStatus(
                id=order.id,
                symbol=order.symbol,
                qty=order.qty,
                filled_qty=order.filled_qty,
                side=order.side,
                limit_price=order.limit_price,
                status=order.status,
                filled_avg_price=latest_update.price or order.filled_avg_price,
                submitted_at=order.submitted_at,
                filled_at=latest_update.timestamp,
                replaced_at=order.replaced_at,
                replaced_by=order.replaced_by,
                replaces=order.replaces,
            )
            position = self._process_exit_fill(
                session_id=session_id,
                position=position,
                exit_fill=fill_snapshot,
                reason=working_exit.reason,
                submitted_at=submitted_at,
                filled_quantity=latest_update.quantity,
            )
            working_exit.last_trade_update_at = latest_update.timestamp
            working_exit.last_filled_qty = max(
                int(order.filled_qty),
                working_exit.last_filled_qty + latest_update.quantity,
            )
        filled_qty = int(order.filled_qty)
        new_fill_qty = max(filled_qty - working_exit.last_filled_qty, 0)
        if new_fill_qty > 0:
            position = self._process_exit_fill(
                session_id=session_id,
                position=position,
                exit_fill=order,
                reason=working_exit.reason,
                submitted_at=submitted_at,
                filled_quantity=new_fill_qty,
            )
            working_exit.last_filled_qty = filled_qty
        if order.status in FINAL_ORDER_STATUSES or int(order.qty) <= filled_qty:
            return position, None
        working_exit.limit_price = float(order.limit_price or working_exit.limit_price)
        return position, working_exit

    def _reprice_working_exit_order(
        self,
        *,
        session_id: str,
        working_exit: _WorkingExitOrder,
        requested_quantity: int,
        quote: OptionQuote | None,
        order_registry: _OrderRegistry,
        urgent: bool,
    ) -> _WorkingExitOrder | None:
        """Replace or resubmit a stale working exit order using the latest quote."""
        metadata = order_registry.metadata(working_exit.order_id)
        if metadata is None or quote is None:
            return None
        stale_seconds = URGENT_QUOTE_STALE_SECONDS if urgent else QUOTE_STALE_SECONDS
        if (datetime.now(tz=UTC) - quote.timestamp).total_seconds() > stale_seconds:
            return working_exit
        current_order = self._gateway.get_order(working_exit.order_id)
        if current_order.status not in WORKING_ORDER_REPRICE_STATUSES:
            return working_exit
        age_seconds = (datetime.now(tz=UTC) - metadata.submitted_at).total_seconds()
        minimum_age = URGENT_EXIT_REPRICE_SECONDS if urgent else NORMAL_EXIT_REPRICE_SECONDS
        if age_seconds < minimum_age:
            return working_exit
        target_price = _exit_limit_from_quote(
            quote=quote,
            urgent=urgent,
            attempts=metadata.replace_attempts,
            age_seconds=age_seconds,
        )
        current_limit = float(current_order.limit_price or 0.0)
        if target_price >= current_limit - 0.009:
            return working_exit
        remaining_quantity = min(
            requested_quantity,
            max(int(current_order.qty - current_order.filled_qty), 0),
        )
        if remaining_quantity <= 0:
            return None
        replacement_submitted_at = datetime.now(tz=UTC)
        try:
            replacement = self._gateway.replace_order(
                working_exit.order_id,
                quantity=remaining_quantity,
                limit_price=target_price,
            )
        except Exception:  # noqa: BLE001
            replacement = self._cancel_and_resubmit_exit_order(
                session_id=session_id,
                working_exit=working_exit,
                quantity=remaining_quantity,
                limit_price=target_price,
                order_registry=order_registry,
            )
            if replacement is None:
                return working_exit
        else:
            self._record_session_event(
                session_id=session_id,
                level="INFO",
                event_type="exit_order_repriced",
                message=(
                    f"EXIT repriced {format_option_symbol(working_exit.symbol)} "
                    f"qty={remaining_quantity} "
                    f"limit={target_price:.2f} reason={metadata.reason} "
                    f"order_id={replacement.id} prior_order_id={working_exit.order_id}"
                ),
            )
        order_registry.register(
            order_id=str(replacement.id),
            action=metadata.action,
            reason=metadata.reason,
            submitted_at=replacement_submitted_at,
            replace_attempts=metadata.replace_attempts + 1,
        )
        self._save_live_order_from_broker(
            session_id=session_id,
            order=replacement,
            action=metadata.action,
            submitted_at=replacement_submitted_at,
            reason=metadata.reason,
        )
        return _WorkingExitOrder(
            order_id=str(replacement.id),
            symbol=working_exit.symbol,
            reason=working_exit.reason,
            submitted_at=replacement_submitted_at,
            limit_price=float(replacement.limit_price or target_price),
            last_filled_qty=int(float(getattr(replacement, "filled_qty", 0) or 0)),
        )

    def _cancel_and_resubmit_exit_order(
        self,
        *,
        session_id: str,
        working_exit: _WorkingExitOrder,
        quantity: int,
        limit_price: float,
        order_registry: _OrderRegistry,
    ) -> Any | None:
        """Fallback to cancel and resubmit when the broker rejects a replace call."""
        metadata = order_registry.metadata(working_exit.order_id)
        if metadata is None:
            return None
        self._record_session_event(
            session_id=session_id,
            level="WARNING",
            event_type="exit_order_cancel_requested",
            message=(
                f"Requested cancel for exit order {working_exit.order_id} before repricing "
                f"{format_option_symbol(working_exit.symbol)}."
            ),
        )
        self._gateway.cancel_order(working_exit.order_id)
        canceled_order = self._wait_for_order_status(
            order_id=working_exit.order_id,
            statuses={"canceled"},
            timeout_seconds=1.0,
        )
        if canceled_order is None:
            return None
        self._save_canceled_live_order(
            session_id=session_id,
            order=canceled_order,
            action=OrderAction.SELL_TO_CLOSE.value,
            submitted_at=metadata.submitted_at,
            reason=f"{metadata.reason} repriced cancel",
        )
        return self._submit_exit_order(
            session_id=session_id,
            symbol=working_exit.symbol,
            requested_quantity=quantity,
            limit_price=limit_price,
            reason=metadata.reason,
            event_type="exit_order_repriced",
        )

    def _persist_trade_update_order_state(
        self,
        *,
        session_id: str,
        update: _ObservedTradeUpdate,
        order_registry: _OrderRegistry,
    ) -> None:
        """Mirror broker-confirmed order status into live_orders and session events."""
        metadata = order_registry.metadata(update.order_id)
        if metadata is None:
            return
        order = self._gateway.get_order(update.order_id)
        if (
            update.replaced_by_order_id is not None
            or update.replaces_order_id is not None
            or update.replaced_at is not None
        ):
            order = AlpacaOrderStatus(
                id=order.id,
                symbol=order.symbol,
                qty=order.qty,
                filled_qty=order.filled_qty,
                side=order.side,
                limit_price=order.limit_price,
                status=order.status,
                filled_avg_price=order.filled_avg_price,
                submitted_at=order.submitted_at,
                filled_at=order.filled_at,
                replaced_at=update.replaced_at or order.replaced_at,
                replaced_by=update.replaced_by_order_id or order.replaced_by,
                replaces=update.replaces_order_id or order.replaces,
            )
        self._save_live_order_from_broker(
            session_id=session_id,
            order=order,
            action=metadata.action,
            submitted_at=metadata.submitted_at,
            reason=metadata.reason,
        )
        if metadata.confirmed_at is not None or update.status not in WORKING_ORDER_ACK_STATUSES:
            return
        metadata.confirmed_at = update.timestamp
        label = "ENTRY" if metadata.action == OrderAction.BUY_TO_OPEN.value else "EXIT"
        self._record_session_event(
            session_id=session_id,
            level="INFO",
            event_type=(
                "entry_order_confirmed"
                if metadata.action == OrderAction.BUY_TO_OPEN.value
                else "exit_order_confirmed"
            ),
            message=(
                f"{label} confirmed order_id={update.order_id} "
                f"status={update.status} reason={metadata.reason}"
            ),
            observed_at=update.timestamp,
        )

    def _wait_for_order_status(
        self,
        *,
        order_id: str,
        statuses: set[str],
        timeout_seconds: float,
    ) -> AlpacaOrderStatus | None:
        """Wait for one broker order to reach any target status."""
        deadline = datetime.now(tz=UTC) + timedelta(seconds=max(timeout_seconds, 0.0))
        while datetime.now(tz=UTC) <= deadline:
            order = self._gateway.get_order(order_id)
            if order.status in statuses:
                return order
            time.sleep(0.1)
        return None

    def _broker_open_quantity(self, symbol: str) -> int:
        """Return the broker-reported open quantity for one symbol."""
        broker_position = self._gateway.get_open_position(symbol)
        if broker_position is None:
            return 0
        return int(max(broker_position.qty, 0))

    def build_live_selection(
        self,
        *,
        underlyings: tuple[str, ...],
        session_date: date,
        excluded_candidates: set[tuple[str, str, str, datetime]] | None = None,
    ) -> LiveSelection | None:
        """Build the current best live candidate across the configured underlyings."""
        session_start, session_end = session_bounds_utc(session_date)
        now = datetime.now(tz=UTC)
        query_end = min(session_end, now + timedelta(minutes=1))
        ranked_candidates: list[tuple[float, PortfolioCandidate, OptionContract, float]] = []
        excluded = excluded_candidates or set()

        for symbol in underlyings:
            stock_bars = self._gateway.fetch_stock_bars(
                symbol=symbol,
                start=session_start,
                end=query_end,
            )
            if len(stock_bars) < 49:
                continue
            historical_levels = self._load_historical_levels(
                symbol=symbol,
                session_date=session_date,
            )
            for setup in SETUPS:
                candidate = _find_candidate(
                    symbol=symbol,
                    candles=stock_bars,
                    setup=setup,
                    historical_levels=historical_levels,
                    config=self._selector_config,
                )
                if candidate is None:
                    continue
                if (
                    candidate.symbol,
                    candidate.setup.name,
                    candidate.bias.value,
                    candidate.candle.timestamp,
                ) in excluded:
                    continue
                contract_data = self._select_live_contract(
                    candidate=candidate,
                    session_date=session_date,
                )
                if contract_data is None:
                    continue
                contract, entry_limit_price = contract_data
                ranked_candidates.append(
                    (
                        _score_candidate(
                            candidate=candidate,
                            option_entry_price=entry_limit_price,
                            config=self._selector_config,
                        ),
                        candidate,
                        contract,
                        entry_limit_price,
                    )
                )

        if not ranked_candidates:
            return None

        selection_score, candidate, contract, entry_limit_price = max(
            ranked_candidates,
            key=lambda item: item[0],
        )
        stop_price = round(entry_limit_price * _effective_stop_factor(candidate), 2)
        quantity = _determine_quantity(
            entry_price=entry_limit_price,
            stop_price=stop_price,
            risk=self._risk,
        )
        signal = EntrySignal(
            contract=contract,
            generated_at=candidate.candle.timestamp,
            bias=candidate.bias,
            confidence=max(selection_score, 0.0),
            premium_target=entry_limit_price,
            reason=candidate.reason,
        )
        approved, _ = self._daily_risk.can_open_position(signal=signal, quantity=quantity)
        if not approved:
            return None

        return LiveSelection(
            candidate=candidate,
            contract=contract,
            entry_limit_price=entry_limit_price,
            quantity=quantity,
            stop_price=stop_price,
            selection_score=round(selection_score, 4),
        )

    def _load_historical_levels(
        self,
        *,
        symbol: str,
        session_date: date,
    ) -> list[DetectedLevel]:
        stored_levels = self._repository.load_historical_levels(
            symbol=symbol,
            as_of_date=session_date,
            lookback_days=self._selector_config.historical_lookback_days,
            level_config=self._selector_config.level_detection,
        )
        if not stored_levels:
            session_start, _ = session_bounds_utc(session_date)
            historical_bars = self._repository.load_underlying_bars_between(
                symbol=symbol,
                start=session_start
                - timedelta(days=self._selector_config.historical_lookback_days),
                end=session_start - timedelta(minutes=1),
            )
            stored_levels = build_level_book(
                historical_bars,
                session_date=session_date,
                lookback_days=self._selector_config.historical_lookback_days,
                config=self._selector_config.level_detection,
            )
            self._repository.save_historical_levels(
                symbol=symbol,
                as_of_date=session_date,
                levels=stored_levels,
                lookback_days=self._selector_config.historical_lookback_days,
                level_config=self._selector_config.level_detection,
            )
        return stored_levels

    def _prepare_daily_plans(
        self,
        *,
        session_id: str,
        session_date: date,
        underlyings: tuple[str, ...],
    ) -> None:
        planner = PlanningService(
            self._repository,
            level_config=self._selector_config.level_detection,
        )
        for symbol in underlyings:
            try:
                result = planner.build_and_store(
                    symbol=symbol,
                    session_date=session_date,
                    refresh_levels=False,
                    lookback_days=self._selector_config.historical_lookback_days,
                )
            except ValueError as exc:
                self._record_session_event(
                    session_id=session_id,
                    level="WARNING",
                    event_type="plan_skipped",
                    message=f"Plan skipped for {symbol}: {exc}",
                )
                continue
            self._record_session_event(
                session_id=session_id,
                level="INFO",
                event_type="plan_ready",
                message=(
                    f"Stored daily plan for {symbol} with "
                    f"{result.stored_level_count} stored levels and "
                    f"{result.in_play_level_count} in-play levels."
                ),
            )

    def _select_live_contract(
        self,
        *,
        candidate: PortfolioCandidate,
        session_date: date,
    ) -> tuple[OptionContract, float] | None:
        right = OptionRight.CALL if candidate.bias is Bias.BULLISH else OptionRight.PUT
        chain = self._gateway.fetch_option_chain(
            underlying=candidate.symbol,
            expiration=session_date,
            option_right=right,
        )
        snapshots = {contract.symbol: (contract, quote) for contract, quote, _ in chain}
        base_strike = round(candidate.candle.close)
        if right is OptionRight.CALL:
            strike_candidates = (
                [base_strike, base_strike + 1, base_strike - 1]
                if candidate.setup.strike_offset == 0
                else [
                    base_strike + candidate.setup.strike_offset,
                    base_strike + candidate.setup.strike_offset + 1,
                    base_strike,
                    base_strike + candidate.setup.strike_offset + 2,
                ]
            )
        else:
            strike_candidates = (
                [base_strike, base_strike - 1, base_strike + 1]
                if candidate.setup.strike_offset == 0
                else [
                    base_strike - candidate.setup.strike_offset,
                    base_strike - candidate.setup.strike_offset - 1,
                    base_strike,
                    base_strike - candidate.setup.strike_offset - 2,
                ]
            )

        for strike in strike_candidates:
            symbol = build_option_symbol(
                underlying=candidate.symbol,
                expiration=session_date,
                right=right,
                strike=float(strike),
            )
            snapshot = snapshots.get(symbol)
            if snapshot is None:
                continue
            contract, quote = snapshot
            if quote is None or quote.ask_price <= 0:
                continue
            entry_limit = _entry_limit_from_quote(quote)
            if candidate.setup.premium_min <= entry_limit <= candidate.setup.premium_max:
                return contract, entry_limit
        return None

    def _start_trading_stream(
        self,
        *,
        session_id: str,
        trade_updates: _TradeUpdateState,
        order_registry: _OrderRegistry,
    ) -> _StreamRunner:
        stream = self._gateway.create_trading_stream()

        async def handle_trade_update(message: Any) -> None:
            update = _to_observed_trade_update(message)
            if update is not None:
                trade_updates.record(update)
                self._persist_trade_update_order_state(
                    session_id=session_id,
                    update=update,
                    order_registry=order_registry,
                )
                self._record_session_event(
                    session_id=session_id,
                    level="INFO",
                    event_type=f"trade_update_{update.event}",
                    message=_trade_update_message(update),
                    observed_at=update.timestamp,
                )

        stream.subscribe_trade_updates(handle_trade_update)
        runner = _StreamRunner(stream=stream, status=_NoopStatus())
        runner.start()
        return runner

    def _start_option_stream(self, symbol: str, quote_state: _QuoteState) -> _StreamRunner:
        stream = self._gateway.create_option_stream()

        async def handle_quote(message: Any) -> None:
            quote = _to_option_quote(message)
            if quote is not None:
                quote_state.record(quote)

        stream.subscribe_quotes(handle_quote, symbol)
        runner = _StreamRunner(stream=stream, status=_NoopStatus())
        runner.start()
        return runner

    def _wait_for_fill(
        self,
        *,
        order_id: str,
        timeout_seconds: float,
        trade_updates: _TradeUpdateState | None = None,
    ) -> AlpacaOrderStatus | None:
        deadline = datetime.now(tz=UTC) + timedelta(seconds=max(timeout_seconds, 0.0))
        while datetime.now(tz=UTC) <= deadline:
            if trade_updates is not None:
                update = trade_updates.latest(order_id)
                if update is not None:
                    if update.event in {"fill", "partial_fill"} or update.status in {
                        "filled",
                        "partially_filled",
                    }:
                        order = self._gateway.get_order(order_id)
                        if order.filled_qty > 0:
                            return order
                    if update.status in FINAL_ORDER_STATUSES and update.status != "filled":
                        return None
                    if update.event in {
                        "rejected",
                        "canceled",
                        "expired",
                        "order_cancel_rejected",
                        "order_replace_rejected",
                    }:
                        return None
            order = self._gateway.get_order(order_id)
            if order.filled_qty > 0:
                return order
            if order.status in FINAL_ORDER_STATUSES and order.status != "filled":
                return None
            if timeout_seconds <= 0:
                return None
            time.sleep(0.25)
        return None

    def _save_session(
        self,
        *,
        session_id: str,
        session_date: date,
        started_at: datetime,
        finished_at: datetime | None,
        selection: LiveSelection | None,
        status: str,
        detail: str,
    ) -> None:
        self._repository.save_live_trade_session(
            session_id=session_id,
            session_date=session_date,
            started_at=started_at,
            finished_at=finished_at,
            mode="paper-live",
            underlying=selection.candidate.symbol if selection is not None else None,
            setup_name=selection.candidate.setup.name if selection is not None else None,
            bias=selection.candidate.bias.value if selection is not None else None,
            contract_symbol=selection.contract.symbol if selection is not None else None,
            selection_score=selection.selection_score if selection is not None else None,
            status=status,
            detail=detail,
        )


@dataclass
class _NoopStatus:
    started: bool = True
    stopped_cleanly: bool = False
    error: str | None = None


def _selection_key(selection: LiveSelection) -> tuple[str, str, str, datetime]:
    return (
        selection.candidate.symbol,
        selection.candidate.setup.name,
        selection.candidate.bias.value,
        selection.candidate.candle.timestamp,
    )


def _trade_update_message(update: _ObservedTradeUpdate) -> str:
    price = "-" if update.price is None else f"{update.price:.2f}"
    message = (
        f"trade_update event={update.event} status={update.status} "
        f"order_id={update.order_id} symbol={format_option_symbol(update.symbol)} "
        f"quantity={update.quantity} price={price}"
    )
    if update.position_qty is not None:
        message += f" position_qty={update.position_qty}"
    if update.replaced_by_order_id is not None:
        message += f" replaced_by={update.replaced_by_order_id}"
    if update.replaces_order_id is not None:
        message += f" replaces={update.replaces_order_id}"
    return message


def _entry_limit_from_quote(quote: OptionQuote) -> float:
    spread = quote.ask_price - quote.bid_price
    if quote.bid_price > 0 and spread / quote.ask_price <= 0.05:
        return round(quote.mid_price, 2)
    return round(quote.ask_price, 2)


def _exit_limit_from_quote(
    *,
    quote: OptionQuote,
    urgent: bool,
    attempts: int,
    age_seconds: float,
) -> float:
    spread = max(quote.ask_price - quote.bid_price, 0.0)
    mid_price = quote.mid_price
    if not urgent:
        return round(max(quote.bid_price, mid_price - (spread * 0.25)), 2)
    if attempts >= 2 or age_seconds >= 3.0:
        concession = min(0.15, spread * 0.4, mid_price * 0.1)
        return round(max(quote.bid_price - concession, 0.01), 2)
    if attempts >= 1 or age_seconds >= FINAL_EXIT_REPRICE_SECONDS:
        return round(max(quote.bid_price, mid_price - (spread * 0.35)), 2)
    return round(max(quote.bid_price, mid_price - (spread * 0.25)), 2)


def _to_option_quote(message: Any) -> OptionQuote | None:
    bid_price = getattr(message, "bid_price", None)
    ask_price = getattr(message, "ask_price", None)
    timestamp = getattr(message, "timestamp", None)
    symbol = getattr(message, "symbol", None)
    if symbol is None or bid_price is None or ask_price is None:
        return None
    return OptionQuote(
        symbol=str(symbol),
        timestamp=ensure_utc(timestamp or datetime.now(tz=UTC)),
        bid_price=float(bid_price),
        ask_price=float(ask_price),
        bid_size=int(getattr(message, "bid_size", 0) or 0),
        ask_size=int(getattr(message, "ask_size", 0) or 0),
    )


def _stop_grace_until_for_selection(
    *,
    selection: LiveSelection,
    opened_at: datetime,
) -> datetime | None:
    stop_grace_minutes = _stop_grace_minutes_for_candidate(selection.candidate)
    if stop_grace_minutes <= 0:
        return None
    return opened_at + timedelta(minutes=stop_grace_minutes)


def _to_observed_trade_update(message: Any) -> _ObservedTradeUpdate | None:
    order = getattr(message, "order", None)
    if order is None or getattr(order, "id", None) is None:
        return None
    event = getattr(message, "event", "")
    status = getattr(order, "status", "")
    quantity = int(float(getattr(message, "qty", 0) or getattr(order, "filled_qty", 0) or 0))
    price = getattr(message, "price", None)
    if price is None:
        price = getattr(order, "filled_avg_price", None)
    return _ObservedTradeUpdate(
        order_id=str(order.id),
        symbol=str(order.symbol),
        event=str(getattr(event, "value", event)),
        status=str(getattr(status, "value", status)),
        quantity=quantity,
        price=float(price) if price is not None else None,
        timestamp=ensure_utc(getattr(message, "timestamp", datetime.now(tz=UTC))),
        position_qty=(
            int(float(getattr(message, "position_qty", 0)))
            if getattr(message, "position_qty", None) is not None
            else None
        ),
        replaced_by_order_id=(
            str(getattr(order, "replaced_by", None))
            if getattr(order, "replaced_by", None) is not None
            else None
        ),
        replaces_order_id=(
            str(getattr(order, "replaces", None))
            if getattr(order, "replaces", None) is not None
            else None
        ),
        replaced_at=ensure_utc(order.replaced_at)
        if getattr(order, "replaced_at", None) is not None
        else None,
    )
