from datetime import UTC, datetime, timedelta

import pytest

from sitewatch.site_agent.motion import MotionTriggerCounter

T0 = datetime(2026, 12, 21, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def test_rearm_window():
    m = MotionTriggerCounter(rearm_s=30)
    t0 = datetime(2026, 12, 21, tzinfo=UTC)
    assert m.on_motion("c", True, t0)
    assert not m.on_motion("c", True, t0 + timedelta(seconds=5))  # still ON
    m.on_motion("c", False, t0 + timedelta(seconds=6))
    assert not m.on_motion("c", True, t0 + timedelta(seconds=20))  # within re-arm
    m.on_motion("c", False, t0 + timedelta(seconds=21))
    assert m.on_motion("c", True, t0 + timedelta(seconds=31))


def test_rearm_measured_from_last_counted_trigger_not_last_on():
    m = MotionTriggerCounter(rearm_s=30)
    assert m.on_motion("c", True, at(0))
    m.on_motion("c", False, at(1))
    assert not m.on_motion("c", True, at(25))  # uncounted ON
    m.on_motion("c", False, at(26))
    assert m.on_motion("c", True, at(30))  # 30 s after the counted one, not after 25


def test_repeated_on_without_off_never_counts():
    m = MotionTriggerCounter(rearm_s=30)
    assert m.on_motion("c", True, at(0))
    assert not any(m.on_motion("c", True, at(s)) for s in (40, 80, 120))


def test_off_never_counts():
    m = MotionTriggerCounter()
    assert not m.on_motion("c", False, at(0))
    assert m.on_motion("c", True, at(1))  # first ever ON counts


def test_cameras_are_independent():
    m = MotionTriggerCounter(rearm_s=30)
    assert m.on_motion("a", True, at(0))
    assert m.on_motion("b", True, at(1))
    m.on_motion("a", False, at(2))
    assert not m.on_motion("a", True, at(10))


def test_default_rearm_is_30s():
    m = MotionTriggerCounter()
    assert m.on_motion("c", True, at(0))
    m.on_motion("c", False, at(1))
    assert not m.on_motion("c", True, at(29))
    m.on_motion("c", False, at(29.5))
    assert m.on_motion("c", True, at(30))


def test_naive_time_rejected():
    m = MotionTriggerCounter()
    with pytest.raises(ValueError):
        m.on_motion("c", True, datetime(2026, 12, 21))
