from datetime import UTC, datetime

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import Bias, EntrySignal, OptionContract, OptionRight
from codex_trader.domain.risk import DailyRiskManager


def _signal(premium_target: float = 1.5) -> EntrySignal:
    return EntrySignal(
        contract=OptionContract(
            symbol="SPY260318C00560000",
            underlying="SPY",
            expiration="2026-03-18",
            strike=560.0,
            right=OptionRight.CALL,
        ),
        generated_at=datetime(2026, 3, 18, 14, 31, tzinfo=UTC),
        bias=Bias.BULLISH,
        confidence=0.8,
        premium_target=premium_target,
        reason="trend alignment",
    )


def test_risk_manager_rejects_large_position() -> None:
    manager = DailyRiskManager(RiskConfig(max_position_capital=200.0))
    approved, reason = manager.can_open_position(signal=_signal(), quantity=2)
    assert approved is False
    assert reason == "Position cost exceeds capital cap."


def test_risk_manager_stops_after_daily_loss_limit() -> None:
    manager = DailyRiskManager(RiskConfig(max_daily_loss=500.0))
    manager.register_trade_close(-550.0)

    approved, reason = manager.can_open_position(signal=_signal(), quantity=1)

    assert approved is False
    assert reason == "Daily loss limit reached."
