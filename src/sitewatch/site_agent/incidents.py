"""Incident tracker: groups Frigate object updates into incidents with a one-way verdict.

An incident is one burst of activity on one camera. An object joins the newest open
incident on its camera if that incident had activity less than `grouping_window_s` ago;
otherwise it starts a new incident. The incident verdict is the maximum of every
evaluation its objects ever produced, so it never goes down (a person walking out of the
zone, an `end` message, or a config reload cannot lower it).

Time: every tracker time (object first_seen / last_seen / zone_entered_at, incident
started_at / updated_at / ended_at / condition_met_at) comes from the injected clock.
Frigate's own timestamps are ignored, because with a DemoClock the clock is shifted
relative to Frigate's real time and mixing the two would corrupt durations.

Emission: `on_object` and `tick` return an `IncidentUpsert` (with `seq` +1) only for
incidents that changed. For REVIEW/ALERT incidents a change is a verdict raise, new
rule_ids, top_score up by at least 0.05 since the last emission, a new object, a
priority raise, or closing. DISMISSED incidents are emitted only on creation, on close
and when their verdict is raised, so dismissals stay inspectable without noise.
"""

import logging
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Final

from sitewatch.clock import Clock
from sitewatch.contracts import IncidentUpsert, Priority, Verdict
from sitewatch.site_agent.config import SiteConfig
from sitewatch.site_agent.frigate_adapter import FrigateObjectUpdate
from sitewatch.site_agent.rules import Evaluation, ObjectState, evaluate

logger = logging.getLogger(__name__)

TOP_SCORE_STEP: Final = 0.05
_EPSILON: Final = 1e-9
_PRIORITY_RANK: Final[dict[Priority, int]] = {"low": 0, "medium": 1, "high": 2}


@dataclass
class _Incident:
    incident_id: str
    camera: str
    started_at: datetime
    last_activity: datetime  # Frigate activity or stale marking: drives grouping and closing
    last_real_activity: datetime  # last Frigate message: becomes ended_at
    event_ids: list[str] = field(default_factory=list[str])
    labels: set[str] = field(default_factory=set[str])
    verdict: Verdict = Verdict.DISMISSED
    priority: Priority = "low"
    rule_ids: list[str] = field(default_factory=list[str])
    reasons: list[str] = field(default_factory=list[str])
    top_score: float = 0.0
    condition_met_at: datetime | None = None
    trigger_event_id: str | None = None  # object that first raised the verdict above DISMISSED
    ended_at: datetime | None = None
    seq: int = 0
    # What was last emitted, to decide whether there is a change worth emitting.
    sent_verdict: Verdict | None = None
    sent_priority: Priority | None = None
    sent_rule_ids: tuple[str, ...] = ()
    sent_top_score: float = 0.0
    sent_object_count: int = 0
    sent_closed: bool = False

    @property
    def closed(self) -> bool:
        return self.ended_at is not None


def _extend_unique(target: list[str], items: Iterable[str]) -> None:
    for item in items:
        if item not in target:
            target.append(item)


class IncidentTracker:
    def __init__(
        self,
        site: SiteConfig,
        clock: Clock,
        grouping_window_s: int = 60,
        stale_after_s: int = 300,
    ) -> None:
        self._site = site
        self._clock = clock
        self._window_s = grouping_window_s
        self._stale_s = stale_after_s
        self._objects: dict[str, ObjectState] = {}
        self._owner: dict[str, _Incident] = {}  # event_id -> incident
        self._incidents: dict[str, _Incident] = {}  # open incidents, in creation order
        # incidents closed by the latest tick(), kept until the next tick so a caller can
        # still read their trigger_event_id after receiving the closing upsert
        self._just_closed: dict[str, _Incident] = {}

    @property
    def objects(self) -> Mapping[str, ObjectState]:
        """Read-only view of the tracked objects (for inspection and tests)."""
        return MappingProxyType(self._objects)

    def trigger_event_id(self, incident_id: str) -> str | None:
        """Event id of the object whose evaluation first raised the incident to REVIEW/ALERT.

        None while the incident is DISMISSED or unknown. Readable for open incidents and for
        incidents closed by the most recent `tick()` (until the next `tick()`).
        """
        incident = self._incidents.get(incident_id) or self._just_closed.get(incident_id)
        return incident.trigger_event_id if incident is not None else None

    def update_site(self, site: SiteConfig) -> None:
        """Hot reload: live objects are re-evaluated with the new rules on the next tick.

        Existing incidents and their verdicts are kept; a verdict is never lowered.
        """
        self._site = site

    def on_object(self, u: FrigateObjectUpdate) -> list[IncidentUpsert]:
        if u.camera not in {c.name for c in self._site.cameras}:
            logger.debug("ignoring object %s on unknown camera %s", u.event_id, u.camera)
            return []
        now = self._now()
        state = self._objects.get(u.event_id)

        if u.type == "end":
            if state is None:
                logger.debug("ignoring end for unknown object %s", u.event_id)
                return []
            # Keep the last known zones: Frigate often sends `end` with empty zones, and
            # that must not look like the object left the zone before being judged.
            state.ended = True
            state.last_seen = now
            state.top_score = max(state.top_score, u.top_score, u.score)
            incident = self._owner[u.event_id]
        elif state is None:  # `new`, or an `update` we never saw (e.g. after a restart)
            incident = self._incident_for(u.camera, now)
            zones = frozenset(u.current_zones)
            state = ObjectState(
                event_id=u.event_id,
                camera=u.camera,
                label=u.label,
                top_score=max(u.top_score, u.score),
                false_positive=u.false_positive,
                current_zones=zones,
                zone_entered_at=dict.fromkeys(zones, now),
                first_seen=now,
                last_seen=now,
                ended=False,
            )
            self._objects[u.event_id] = state
            self._owner[u.event_id] = incident
            incident.event_ids.append(u.event_id)
        else:
            incident = self._owner[u.event_id]
            zones = frozenset(u.current_zones)
            for zone in zones - state.current_zones:
                state.zone_entered_at[zone] = now
            for zone in state.current_zones - zones:
                state.zone_entered_at.pop(zone, None)
            state.current_zones = zones
            state.label = u.label
            state.top_score = max(state.top_score, u.top_score, u.score)
            state.false_positive = u.false_positive
            state.last_seen = now
            state.ended = False  # an update after a stale marking revives the object

        incident.labels.add(state.label)
        incident.last_activity = max(incident.last_activity, now)
        incident.last_real_activity = now
        self._apply(incident, state, now)
        upsert = self._emit_if_changed(incident, now)
        return [upsert] if upsert is not None else []

    def tick(self) -> list[IncidentUpsert]:
        now = self._now()
        self._just_closed.clear()
        out: list[IncidentUpsert] = []
        for incident in list(self._incidents.values()):
            states = [self._objects[e] for e in incident.event_ids]
            for state in states:
                if state.ended:
                    continue  # an ended object's last evaluation is final
                if (now - state.last_seen).total_seconds() >= self._stale_s:
                    logger.info("object %s stale; marking ended", state.event_id)
                    state.ended = True
                    incident.last_activity = max(incident.last_activity, now)
                    continue
                self._apply(incident, state, now)
            idle_s = (now - incident.last_activity).total_seconds()
            if all(s.ended for s in states) and idle_s >= self._window_s:
                incident.ended_at = incident.last_real_activity
            upsert = self._emit_if_changed(incident, now)
            if upsert is not None:
                out.append(upsert)
            if incident.closed:
                self._forget(incident)
        return out

    # --- internals ---------------------------------------------------------------------

    def _now(self) -> datetime:
        now = self._clock.now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock returned a naive datetime")
        return now

    def _incident_for(self, camera: str, now: datetime) -> _Incident:
        candidates = [
            i
            for i in self._incidents.values()
            if i.camera == camera and (now - i.last_activity).total_seconds() < self._window_s
        ]
        if candidates:
            return max(candidates, key=lambda i: i.last_activity)
        incident = _Incident(
            incident_id=str(uuid.uuid4()),
            camera=camera,
            started_at=now,
            last_activity=now,
            last_real_activity=now,
        )
        self._incidents[incident.incident_id] = incident
        return incident

    def _apply(self, incident: _Incident, state: ObjectState, now: datetime) -> None:
        ev: Evaluation = evaluate(state, self._site, now)
        if ev.verdict.rank > incident.verdict.rank:
            if incident.trigger_event_id is None:
                incident.trigger_event_id = state.event_id
            if ev.verdict is Verdict.ALERT or incident.condition_met_at is None:
                incident.condition_met_at = now  # first REVIEW sets it, first ALERT resets it
            incident.verdict = ev.verdict
            incident.priority = ev.priority
        elif ev.verdict is incident.verdict:
            if _PRIORITY_RANK[ev.priority] > _PRIORITY_RANK[incident.priority]:
                incident.priority = ev.priority
        _extend_unique(incident.rule_ids, ev.rule_ids)
        _extend_unique(incident.reasons, ev.reasons)
        incident.top_score = max(incident.top_score, state.top_score)

    def _changed(self, incident: _Incident) -> bool:
        if incident.seq == 0:
            return True
        if incident.closed and not incident.sent_closed:
            return True
        if incident.verdict is not incident.sent_verdict:
            return True
        if incident.verdict is Verdict.DISMISSED:
            return False
        return (
            incident.priority != incident.sent_priority
            or tuple(incident.rule_ids) != incident.sent_rule_ids
            or incident.top_score >= incident.sent_top_score + TOP_SCORE_STEP - _EPSILON
            or len(incident.event_ids) != incident.sent_object_count
        )

    def _emit_if_changed(self, incident: _Incident, now: datetime) -> IncidentUpsert | None:
        if not self._changed(incident):
            return None
        incident.seq += 1
        incident.sent_verdict = incident.verdict
        incident.sent_priority = incident.priority
        incident.sent_rule_ids = tuple(incident.rule_ids)
        incident.sent_top_score = incident.top_score
        incident.sent_object_count = len(incident.event_ids)
        incident.sent_closed = incident.closed
        return IncidentUpsert(
            incident_id=incident.incident_id,
            site_id=self._site.site_id,
            camera=incident.camera,
            seq=incident.seq,
            verdict=incident.verdict,
            priority=incident.priority,
            labels=sorted(incident.labels),
            top_score=incident.top_score,
            rule_ids=list(incident.rule_ids),
            reasons=list(incident.reasons),
            frigate_event_ids=list(incident.event_ids),
            started_at=incident.started_at,
            updated_at=now,
            ended_at=incident.ended_at,
            condition_met_at=incident.condition_met_at,
            demo_time=bool(getattr(self._clock, "is_demo", False)),
        )

    def _forget(self, incident: _Incident) -> None:
        del self._incidents[incident.incident_id]
        self._just_closed[incident.incident_id] = incident
        for event_id in incident.event_ids:
            self._objects.pop(event_id, None)
            self._owner.pop(event_id, None)
