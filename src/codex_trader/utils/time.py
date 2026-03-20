"""Time conversion helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

EASTERN_TZ = ZoneInfo("America/New_York")


def ensure_utc(value: datetime) -> datetime:
    """Return a timezone-aware UTC datetime."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_market_time(value: datetime) -> datetime:
    """Convert a datetime to ET."""
    return ensure_utc(value).astimezone(EASTERN_TZ)


def market_date_key(value: datetime) -> str:
    """Return the ET session date key for a UTC or ET timestamp."""
    return to_market_time(value).strftime("%Y-%m-%d")


def current_market_date(now: datetime | None = None) -> date:
    """Return the current ET market date."""
    current = now or datetime.now(tz=UTC)
    return to_market_time(current).date()


def session_bounds_utc(session_date: date) -> tuple[datetime, datetime]:
    """Return regular-hours session bounds in UTC for an ET market date."""
    start = datetime.combine(session_date, time(9, 30), tzinfo=EASTERN_TZ)
    end = datetime.combine(session_date, time(16, 0), tzinfo=EASTERN_TZ)
    return start.astimezone(UTC), end.astimezone(UTC)
