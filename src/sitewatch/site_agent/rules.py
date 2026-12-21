"""Rules engine: turns a tracked object into ALERT / REVIEW / DISMISSED with readable reasons.

Safety bias: a person during monitored hours is never silently dismissed. A person who
fails an alert rule (low score, too brief) or matches no rule becomes REVIEW, not DISMISSED.
Only an explicit `allow` rule, a score below REVIEW_MIN_SCORE, or being outside every
schedule can dismiss a person.

`evaluate` is pure: no I/O and no clock; `now` must be timezone-aware.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sitewatch.contracts import Priority, Verdict
from sitewatch.site_agent.config import Rule, SiteConfig

REVIEW_MIN_SCORE: Final = 0.5
_PRIORITY_RANK: Final[dict[Priority, int]] = {"low": 0, "medium": 1, "high": 2}


@dataclass
class ObjectState:
    event_id: str
    camera: str
    label: str
    top_score: float
    false_positive: bool
    current_zones: frozenset[str]
    zone_entered_at: dict[str, datetime]
    first_seen: datetime
    last_seen: datetime
    ended: bool


@dataclass(frozen=True)
class Evaluation:
    verdict: Verdict
    priority: Priority
    rule_ids: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class _Candidate:
    verdict: Verdict
    priority: Priority
    rule_id: str | None
    reason: str


def _camera_matches(rule: Rule, state: ObjectState) -> bool:
    return rule.cameras is None or state.camera in rule.cameras


def _in_scope(rule: Rule, state: ObjectState, site: SiteConfig, local: datetime) -> bool:
    if not _camera_matches(rule, state) or state.label not in rule.objects:
        return False
    if rule.zones is not None and not set(rule.zones) & state.current_zones:
        return False
    schedule = rule.schedule if rule.schedule is not None else site.monitoring_schedule
    return schedule.is_active(local)


def _duration_s(rule: Rule, state: ObjectState, now: datetime) -> float:
    end = min(now, state.last_seen) if state.ended else now
    if rule.zones is None:
        return (end - state.first_seen).total_seconds()
    zones = set(rule.zones) & state.current_zones
    starts = [state.zone_entered_at.get(z, state.first_seen) for z in zones]
    return max((end - s).total_seconds() for s in starts)


def _unmet_reason(rule: Rule, state: ObjectState, duration: float) -> str:
    if state.false_positive:
        return f"{rule.id} not yet met (unconfirmed detection)"
    parts: list[str] = []
    if state.top_score < rule.min_score:
        parts.append(f"score {state.top_score:.2f} < {rule.min_score:.2f}")
    if duration < rule.min_duration_s:
        parts.append(f"present {int(duration)} s < {rule.min_duration_s} s")
    return f"{rule.id} not yet met ({'; '.join(parts)})"


def _dismissal_reason(
    state: ObjectState,
    site: SiteConfig,
    local: datetime,
    in_scope: list[Rule],
    now: datetime,
) -> str:
    """First applicable reason for a dismissal.

    Non-person: "<label> not monitored" (no rule on this camera lists the label) is checked
    before "outside monitoring schedule", so a bird at noon reads "bird not monitored".
    Person: "outside monitoring schedule" first, then "score <s> below <min>".
    """
    is_person = state.label == "person"
    listing = [r for r in site.rules if _camera_matches(r, state) and state.label in r.objects]
    site_active = site.monitoring_schedule.is_active(local)

    def rule_active(rule: Rule) -> bool:
        return (rule.schedule or site.monitoring_schedule).is_active(local)

    outside = not site_active and not any(rule_active(r) for r in listing)
    if state.false_positive and not is_person:
        return "unconfirmed detection"
    if not is_person and not listing:
        return f"{state.label} not monitored"
    if outside:
        return "outside monitoring schedule"
    if is_person:
        if state.top_score < REVIEW_MIN_SCORE:
            return f"score {state.top_score:.2f} below {REVIEW_MIN_SCORE:.2f}"
        return "outside monitoring schedule"
    if in_scope:
        timed_out = [r for r in in_scope if r.kind == "alert" and state.top_score >= r.min_score]
        if timed_out:  # score passed, so the duration is what failed
            return "; ".join(_unmet_reason(r, state, _duration_s(r, state, now)) for r in timed_out)
        lowest = min(r.min_score for r in in_scope)
        return f"score {state.top_score:.2f} below {lowest:.2f}"
    return f"{state.label} not in a monitored zone"


def evaluate(state: ObjectState, site: SiteConfig, now: datetime) -> Evaluation:
    if now.tzinfo is None:
        raise ValueError("evaluate requires an aware datetime for now")
    local = now.astimezone(site.tz)
    is_person = state.label == "person"
    in_scope = [r for r in site.rules if _in_scope(r, state, site, local)]

    # 1. allow rules suppress everything.
    for rule in in_scope:
        if rule.kind == "allow":
            return Evaluation(Verdict.DISMISSED, "low", (rule.id,), (f"allowed by {rule.id}",))

    candidates: list[_Candidate] = []
    for rule in in_scope:
        if rule.kind != "alert":
            continue
        duration = _duration_s(rule, state, now)
        met = (
            not state.false_positive
            and state.top_score >= rule.min_score
            and duration >= rule.min_duration_s
        )
        if met:  # 2. rule matched
            candidates.append(
                _Candidate(
                    Verdict(rule.verdict_on_match),
                    rule.priority,
                    rule.id,
                    f"{rule.id}: {rule.description}",
                )
            )
        elif is_person and state.top_score >= REVIEW_MIN_SCORE:  # 3. near miss -> review
            candidates.append(
                _Candidate(Verdict.REVIEW, "medium", rule.id, _unmet_reason(rule, state, duration))
            )

    # 4. a person during monitored hours with no candidates is still reviewed.
    if (
        not candidates
        and is_person
        and site.monitoring_schedule.is_active(local)
        and state.top_score >= REVIEW_MIN_SCORE
    ):
        candidates.append(_Candidate(Verdict.REVIEW, "medium", None, "person, no matching rule"))

    # 5. highest verdict wins, ties by priority; winner first, others in rule order.
    if candidates:
        winner = max(candidates, key=lambda c: (c.verdict.rank, _PRIORITY_RANK[c.priority]))
        ordered = [winner, *(c for c in candidates if c is not winner)]
        return Evaluation(
            winner.verdict,
            winner.priority,
            tuple(c.rule_id for c in ordered if c.rule_id is not None),
            tuple(c.reason for c in ordered),
        )

    # 6. dismissed.
    return Evaluation(
        Verdict.DISMISSED, "low", (), (_dismissal_reason(state, site, local, in_scope, now),)
    )
