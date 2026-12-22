"""Scoring report models shared by `sitewatch.sim` (writes) and `sitewatch.console` (reads).

Neutral module: imports neither package, so there is no cycle between them.
"""

from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, Field

from sitewatch.contracts import Verdict

Status = Literal["pass", "fail", "insufficient_sample", "n/a"]


class IncidentView(BaseModel):
    """The slice of the console's incident JSON used for scoring."""

    incident_id: str
    camera: str
    verdict: Verdict
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    first_alert_received_at: AwareDatetime | None = None
    clock_skew: bool = False


class TargetResult(BaseModel):
    label: str
    target: str
    value: str
    status: Status


class EventResult(BaseModel):
    event_id: str
    clip: str
    camera: str
    description: str
    expected: str
    caught: bool
    incident_id: str | None = None
    verdict: str | None = None
    latency_s: float | None = None
    times_approximate: bool = False


class NoiseLike(Protocol):
    """Anything with the console's motion-trigger count (e.g. console.db.NoiseMetrics)."""

    @property
    def motion_triggers(self) -> int: ...


class NoiseCounts(BaseModel):
    motion_triggers: int = 0
    alerts: int = 0
    reviews: int = 0
    dismissed: int = 0
    motion_only: int = 0


class ScoreReport(BaseModel):
    generated_at: AwareDatetime
    run_start: AwareDatetime | None = None
    clips: int
    labelled_events: int
    real_events: int
    caught: int
    missed: list[str]
    recall: float | None
    alerts: int
    reviews: int
    false_alerts: int
    false_alert_ids: list[str]
    false_alert_rate: float | None
    false_alert_notes: list[str] = []
    duplicate_alerts: int = 0
    duplicate_alert_ids: list[str] = []
    motion_triggers: int
    reduction: float | None
    to_check_reduction: float | None
    latency_p50_s: float | None
    latency_max_s: float | None
    clock_skew_incident_ids: list[str]
    per_event: list[EventResult]
    targets: dict[str, TargetResult]
    sample_statement: str = Field(max_length=300)
