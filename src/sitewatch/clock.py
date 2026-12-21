"""Clock abstraction so time can be controlled in tests and demos."""

from datetime import UTC, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo


class Clock(Protocol):
    def now(self) -> datetime:
        """Current instant, UTC-aware."""
        ...


class SystemClock:
    is_demo = False

    def now(self) -> datetime:
        return datetime.now(UTC)


class DemoClock:
    """Runs at real speed, but starts at a chosen site-local time of day."""

    is_demo = True

    def __init__(
        self, site_tz: ZoneInfo, site_local_start: time, real: Clock | None = None
    ) -> None:
        real = real if real is not None else SystemClock()
        self._real = real
        real_start = real.now()
        local_date = real_start.astimezone(site_tz).date()
        target = datetime.combine(local_date, site_local_start, tzinfo=site_tz)
        self._offset: timedelta = target.astimezone(UTC) - real_start

    def now(self) -> datetime:
        return self._real.now() + self._offset
