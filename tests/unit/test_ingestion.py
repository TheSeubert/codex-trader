from datetime import date

from codex_trader.services.ingestion import IngestionService, SessionSeedResult


class FakeGateway:
    def list_trading_days(self, start_date: date, end_date: date) -> tuple[date, ...]:
        assert start_date == date(2026, 2, 13)
        assert end_date == date(2026, 2, 17)
        return (date(2026, 2, 13), date(2026, 2, 17))


class StubIngestionService(IngestionService):
    def __init__(self) -> None:
        super().__init__(gateway=FakeGateway(), repository=object())
        self.seeded_days: list[date] = []

    def seed_session_dataset(
        self,
        underlying: str,
        session_date: date,
        strike_distance: int = 5,
    ) -> SessionSeedResult:
        self.seeded_days.append(session_date)
        return SessionSeedResult(
            underlying=underlying,
            session_date=session_date,
            underlying_bars=390,
            option_contracts=12,
            option_bars=4680,
        )


class StubUnderlyingRangeIngestionService(IngestionService):
    def __init__(self) -> None:
        super().__init__(gateway=FakeGateway(), repository=object())
        self.seeded_ranges: list[tuple[date, date]] = []

    def seed_underlying_range(self, symbol, start, end):  # noqa: ANN001
        self.seeded_ranges.append((start.date(), end.date()))
        return 390


def test_seed_date_range_uses_exchange_calendar_days() -> None:
    service = StubIngestionService()

    result = service.seed_date_range(
        underlying="SPY",
        start_date=date(2026, 2, 13),
        end_date=date(2026, 2, 17),
        strike_distance=4,
    )

    assert service.seeded_days == [date(2026, 2, 13), date(2026, 2, 17)]
    assert [session.session_date for session in result.sessions] == [
        date(2026, 2, 13),
        date(2026, 2, 17),
    ]


def test_seed_underlying_session_range_uses_exchange_calendar_days() -> None:
    service = StubUnderlyingRangeIngestionService()

    inserted = service.seed_underlying_session_range(
        underlying="SPY",
        start_date=date(2026, 2, 13),
        end_date=date(2026, 2, 17),
    )

    assert service.seeded_ranges == [
        (date(2026, 2, 13), date(2026, 2, 13)),
        (date(2026, 2, 17), date(2026, 2, 17)),
    ]
    assert inserted == 780
