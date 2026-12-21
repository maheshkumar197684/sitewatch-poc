"""Wire contracts shared by the site agent, console and simulator."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, field_validator

Priority = Literal["low", "medium", "high"]


class Verdict(StrEnum):
    DISMISSED = "DISMISSED"
    REVIEW = "REVIEW"
    ALERT = "ALERT"

    @property
    def rank(self) -> int:
        return _RANKS[self]


_RANKS: dict[Verdict, int] = {Verdict.DISMISSED: 0, Verdict.REVIEW: 1, Verdict.ALERT: 2}


def max_verdict(a: Verdict, b: Verdict) -> Verdict:
    return a if a.rank >= b.rank else b


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value


class IncidentUpsert(BaseModel):
    incident_id: str
    site_id: str
    camera: str
    seq: int
    verdict: Verdict
    priority: Priority
    labels: list[str]
    top_score: float
    rule_ids: list[str]
    reasons: list[str]
    frigate_event_ids: list[str]
    started_at: datetime
    updated_at: datetime
    ended_at: datetime | None
    condition_met_at: datetime | None
    demo_time: bool

    @field_validator("started_at", "updated_at", "ended_at", "condition_met_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_aware(value)


class Heartbeat(BaseModel):
    site_id: str
    sent_at: datetime
    cameras: dict[str, Literal["online", "offline"]]
    config_version: str
    config_error: str | None

    @field_validator("sent_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return _require_aware(value)


class MotionTriggerBatch(BaseModel):
    site_id: str
    camera: str
    trigger_times: list[datetime]

    @field_validator("trigger_times")
    @classmethod
    def _aware(cls, value: list[datetime]) -> list[datetime]:
        for item in value:
            _require_aware(item)
        return value


_INCIDENT_ID_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}")
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def is_valid_incident_id(value: str) -> bool:
    """Shared by the agent and console: the id becomes a URL segment and a directory name."""
    if value.endswith(".") or not _INCIDENT_ID_RE.fullmatch(value):
        return False
    return value.split(".", 1)[0].upper() not in _RESERVED_NAMES
