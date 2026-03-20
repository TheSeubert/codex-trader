from datetime import UTC, datetime

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import ManagedPosition, OptionContract, OptionQuote, OptionRight
from codex_trader.domain.positions import PositionManager


def _position() -> ManagedPosition:
    return ManagedPosition(
        contract=OptionContract(
            symbol="SPY260318C00560000",
            underlying="SPY",
            expiration="2026-03-18",
            strike=560.0,
            right=OptionRight.CALL,
        ),
        opened_at=datetime(2026, 3, 18, 14, 30, tzinfo=UTC),
        quantity=4,
        entry_price=1.0,
        stop_price=0.7,
        take_profit_levels=(0.2, 0.4, 0.5),
    )


def test_position_manager_generates_first_partial_and_break_even_protection() -> None:
    manager = PositionManager(RiskConfig())
    position = _position()
    quote = OptionQuote(
        symbol=position.contract.symbol,
        timestamp=datetime(2026, 3, 18, 14, 35, tzinfo=UTC),
        bid_price=1.22,
        ask_price=1.28,
    )

    decision = manager.evaluate_quote(position=position, quote=quote)

    assert len(decision.intents) == 1
    assert decision.intents[0].quantity == 2
    assert decision.position.stop_at_break_even is True


def test_position_manager_triggers_hard_stop() -> None:
    manager = PositionManager(RiskConfig())
    position = _position()
    quote = OptionQuote(
        symbol=position.contract.symbol,
        timestamp=datetime(2026, 3, 18, 14, 32, tzinfo=UTC),
        bid_price=0.68,
        ask_price=0.72,
    )

    decision = manager.evaluate_quote(position=position, quote=quote)

    assert len(decision.intents) == 1
    assert decision.intents[0].quantity == 4
    assert decision.intents[0].reason == "hard stop"


def test_position_manager_defers_hard_stop_during_stop_grace() -> None:
    manager = PositionManager(RiskConfig())
    position = _position()
    position.stop_grace_until = datetime(2026, 3, 18, 14, 35, tzinfo=UTC)
    quote = OptionQuote(
        symbol=position.contract.symbol,
        timestamp=datetime(2026, 3, 18, 14, 32, tzinfo=UTC),
        bid_price=0.68,
        ask_price=0.72,
    )

    decision = manager.evaluate_quote(position=position, quote=quote)

    assert decision.intents == ()


def test_position_manager_triggers_hard_stop_after_stop_grace_expires() -> None:
    manager = PositionManager(RiskConfig())
    position = _position()
    position.stop_grace_until = datetime(2026, 3, 18, 14, 35, tzinfo=UTC)
    quote = OptionQuote(
        symbol=position.contract.symbol,
        timestamp=datetime(2026, 3, 18, 14, 36, tzinfo=UTC),
        bid_price=0.68,
        ask_price=0.72,
    )

    decision = manager.evaluate_quote(position=position, quote=quote)

    assert len(decision.intents) == 1
    assert decision.intents[0].reason == "hard stop"
