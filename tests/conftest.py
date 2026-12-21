from datetime import UTC, datetime, timedelta
from typing import Any


class FakeClock:
    """Manually advanced clock for tests. Constructed from a UTC-aware datetime."""

    is_demo = False

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("FakeClock requires an aware datetime")
        self._now = start.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


def valid_incident_kwargs(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "incident_id": "inc-1",
        "site_id": "site-a",
        "camera": "front",
        "seq": 1,
        "verdict": "ALERT",
        "priority": "high",
        "labels": ["person"],
        "top_score": 0.91,
        "rule_ids": ["night-person"],
        "reasons": ["person at night"],
        "frigate_event_ids": ["evt-1"],
        "started_at": datetime(2026, 12, 21, 23, 0, tzinfo=UTC),
        "updated_at": datetime(2026, 12, 21, 23, 1, tzinfo=UTC),
        "ended_at": None,
        "condition_met_at": None,
        "demo_time": False,
    }
    base.update(overrides)
    return base
