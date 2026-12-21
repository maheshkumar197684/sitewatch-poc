from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from sitewatch.clock import DemoClock, SystemClock
from tests.conftest import FakeClock


def test_demo_clock_starts_at_requested_site_time():
    real = FakeClock(datetime(2026, 12, 21, 15, 0, tzinfo=UTC))
    c = DemoClock(ZoneInfo("America/Chicago"), time(23, 0), real=real)
    assert c.now().astimezone(ZoneInfo("America/Chicago")).time() == time(23, 0)
    real.advance(seconds=90)
    assert c.now().astimezone(ZoneInfo("America/Chicago")).time() == time(23, 1, 30)
    assert c.is_demo


def test_demo_clock_now_is_utc_aware():
    real = FakeClock(datetime(2026, 12, 21, 15, 0, tzinfo=UTC))
    c = DemoClock(ZoneInfo("America/Chicago"), time(23, 0), real=real)
    assert c.now().utcoffset() == UTC.utcoffset(None)


def test_system_clock_is_aware_and_not_demo():
    clock = SystemClock()
    assert clock.now().tzinfo is not None
    assert clock.now().utcoffset().total_seconds() == 0  # type: ignore[union-attr]
    assert not clock.is_demo
