"""Score the console's incidents against the labelled clips of a recorded run.

Pure scoring (`score`) plus the demo-only plumbing: fetch incidents and noise metrics from the
console as the operator, write `results/score-<ts>.json` + `.md`. The console's /results page
renders the newest JSON, validated against `ScoreReport`.

Numbers are measured on staged test footage, not field data; the report says so and refuses to
call a recall target pass/fail on fewer than `MIN_SAMPLE` real events.
"""

import logging
import statistics
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

import httpx
from pydantic import AwareDatetime, BaseModel, Field

from sitewatch.console.db import NoiseMetrics
from sitewatch.contracts import Verdict
from sitewatch.sim.footage import LabelEvent, Labels, RunEntry, load_labels, load_manifest

log = logging.getLogger(__name__)

TOLERANCE: Final = timedelta(seconds=5)
MIN_SAMPLE: Final = 5
PAGE: Final = 500
TARGET_RECALL: Final = 0.95
TARGET_REDUCTION: Final = 0.90
TARGET_FALSE_ALERT_RATE: Final = 0.05
TARGET_LATENCY_S: Final = 5.0

Status = Literal["pass", "fail", "insufficient_sample", "n/a"]


class ScoreError(RuntimeError):
    """Scoring could not run (missing labels, console unreachable, bad credentials)."""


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
    motion_triggers: int
    reduction: float | None
    to_check_reduction: float | None
    latency_p50_s: float | None
    latency_max_s: float | None
    clock_skew_incident_ids: list[str]
    per_event: list[EventResult]
    targets: dict[str, TargetResult]
    sample_statement: str = Field(max_length=300)


def _end(inc: IncidentView, now: datetime) -> datetime:
    return inc.ended_at if inc.ended_at is not None else now


def _overlaps(inc: IncidentView, lo: datetime, hi: datetime, now: datetime) -> bool:
    return inc.started_at <= hi and _end(inc, now) >= lo


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:.1f}%"


def _targets(
    real: int,
    caught: int,
    missed_alert_events: int,
    recall: float | None,
    reduction: float | None,
    fa_rate: float | None,
    latency_max: float | None,
) -> dict[str, TargetResult]:
    if real < MIN_SAMPLE or recall is None:
        recall_status: Status = "insufficient_sample"
    elif recall >= TARGET_RECALL and missed_alert_events == 0:
        recall_status = "pass"
    else:
        recall_status = "fail"

    def check(v: float | None, ok: Callable[[float], bool]) -> Status:
        return "n/a" if v is None else ("pass" if ok(v) else "fail")

    return {
        "recall": TargetResult(
            label="Staged real events caught (recall)",
            target=">= 95%, and every staged intruder",
            value=f"{caught} of {real} ({_pct(recall)})"
            + (f"; fewer than {MIN_SAMPLE} real events" if real < MIN_SAMPLE else ""),
            status=recall_status,
        ),
        "reduction": TargetResult(
            label="Reduction from motion triggers to ALERTs",
            target=">= 90%",
            value=_pct(reduction),
            status=check(reduction, lambda v: v >= TARGET_REDUCTION),
        ),
        "false_alert_rate": TargetResult(
            label="False ALERTs (no real event)",
            target="<= 5% of ALERTs",
            value=_pct(fa_rate),
            status=check(fa_rate, lambda v: v <= TARGET_FALSE_ALERT_RATE),
        ),
        "latency": TargetResult(
            label="Alert latency (worst case, from the labelled alert-due time)",
            target="<= 5 s",
            value="n/a" if latency_max is None else f"{latency_max:.1f} s",
            status=check(latency_max, lambda v: v <= TARGET_LATENCY_S),
        ),
    }


def score(
    run: Sequence[RunEntry],
    labels: Mapping[str, Labels],
    incidents: Sequence[IncidentView],
    noise: NoiseMetrics,
    *,
    now: datetime | None = None,
) -> ScoreReport:
    """Match incidents to labelled events. `labels` is keyed by the run entry's clip name."""
    now = now if now is not None else datetime.now(UTC)
    windows: list[tuple[RunEntry, LabelEvent, datetime, datetime]] = []
    for entry in run:
        if entry.clip not in labels:
            raise ScoreError(f"no labels for clip {entry.clip!r}")
        for ev in labels[entry.clip].events:
            windows.append(
                (
                    entry,
                    ev,
                    entry.wall_start + timedelta(seconds=ev.start_s) - TOLERANCE,
                    entry.wall_start + timedelta(seconds=ev.end_s) + TOLERANCE,
                )
            )
    real = [w for w in windows if w[1].kind == "real"]
    alerts = [i for i in incidents if i.verdict is Verdict.ALERT]
    reviews = [i for i in incidents if i.verdict is Verdict.REVIEW]

    seen: dict[str, int] = {}
    per_event: list[EventResult] = []
    latencies: list[float] = []
    for entry, ev, lo, hi in real:
        seen[ev.id] = seen.get(ev.id, 0) + 1
        event_id = ev.id if seen[ev.id] == 1 else f"{ev.id}#{seen[ev.id]}"
        hits = [
            i
            for i in incidents
            if i.camera == entry.camera
            and i.verdict.rank >= Verdict(ev.expected).rank
            and _overlaps(i, lo, hi, now)
        ]
        result = EventResult(
            event_id=event_id,
            clip=entry.clip,
            camera=entry.camera,
            description=ev.description,
            expected=ev.expected,
            caught=bool(hits),
        )
        if hits:
            # Prefer a trustworthy ALERT with the earliest alert, then any ALERT, then the rest.
            def rank(i: IncidentView) -> tuple[int, int, float]:
                first = i.first_alert_received_at
                return (
                    0 if i.verdict is Verdict.ALERT and not i.clock_skew else 1,
                    0 if i.verdict is Verdict.ALERT else 1,
                    first.timestamp() if first is not None else float("inf"),
                )

            best = min(hits, key=rank)
            result.incident_id = best.incident_id
            result.verdict = best.verdict.value
            result.times_approximate = best.clock_skew
            if (
                best.verdict is Verdict.ALERT
                and not best.clock_skew
                and best.first_alert_received_at is not None
                and ev.alert_due_s is not None
            ):
                due = entry.wall_start + timedelta(seconds=ev.alert_due_s)
                result.latency_s = (best.first_alert_received_at - due).total_seconds()
                latencies.append(result.latency_s)
        per_event.append(result)

    false_ids = [
        a.incident_id
        for a in alerts
        if not any(a.camera == e.camera and _overlaps(a, lo, hi, now) for e, _ev, lo, hi in real)
    ]
    caught = sum(1 for p in per_event if p.caught)
    missed = [p.event_id for p in per_event if not p.caught]
    missed_alert_events = sum(1 for p in per_event if not p.caught and p.expected == "ALERT")
    recall = caught / len(real) if real else None
    fa_rate = len(false_ids) / len(alerts) if alerts else None
    triggers = noise.motion_triggers
    reduction = 1 - len(alerts) / triggers if triggers > 0 else None
    to_check = 1 - (len(alerts) + len(reviews)) / triggers if triggers > 0 else None
    p50 = statistics.median(latencies) if latencies else None
    lmax = max(latencies) if latencies else None
    clips = len({e.clip for e in run})
    labelled = len(windows)
    return ScoreReport(
        generated_at=now,
        run_start=min((e.wall_start for e in run), default=None),
        clips=clips,
        labelled_events=labelled,
        real_events=len(real),
        caught=caught,
        missed=missed,
        recall=recall,
        alerts=len(alerts),
        reviews=len(reviews),
        false_alerts=len(false_ids),
        false_alert_ids=false_ids,
        false_alert_rate=fa_rate,
        motion_triggers=triggers,
        reduction=reduction,
        to_check_reduction=to_check,
        latency_p50_s=p50,
        latency_max_s=lmax,
        clock_skew_incident_ids=sorted({i.incident_id for i in incidents if i.clock_skew}),
        per_event=per_event,
        targets=_targets(len(real), caught, missed_alert_events, recall, reduction, fa_rate, lmax),
        sample_statement=(
            f"Measured on {labelled} labelled events in {clips} clips "
            "- test footage, not field data."
        ),
    )


# --- report files ------------------------------------------------------------------


def render_markdown(r: ScoreReport) -> str:
    def f(v: float | None, unit: str = "") -> str:
        return "n/a" if v is None else f"{v:.1f}{unit}"

    lines = [
        "# SiteWatch scoring report",
        "",
        f"Generated {r.generated_at.isoformat()}. {r.sample_statement}",
        "",
        "| Metric | Target | Result | Status |",
        "|---|---|---|---|",
    ]
    for t in r.targets.values():
        lines.append(f"| {t.label} | {t.target} | {t.value} | {t.status} |")
    lines += [
        "",
        f"- Motion triggers: {r.motion_triggers}; ALERTs: {r.alerts}; REVIEW: {r.reviews}",
        f"- Fewer items to check than raw motion triggers: {_pct(r.to_check_reduction)} "
        f"(ALERTs + REVIEW); reduction to ALERTs only: {_pct(r.reduction)}",
        f"- Alert latency p50 / max: {f(r.latency_p50_s, ' s')} / {f(r.latency_max_s, ' s')}",
        f"- False ALERTs: {r.false_alerts} ({_pct(r.false_alert_rate)})",
        f"- Missed: {', '.join(r.missed) if r.missed else 'none'}",
    ]
    if r.clock_skew_incident_ids:
        lines.append(
            "- Times approximate (site clock skew, excluded from latency): "
            + ", ".join(r.clock_skew_incident_ids)
        )
    lines += [
        "",
        "| Event | Camera | Expected | Caught | Incident | Latency |",
        "|---|---|---|---|---|---|",
    ]
    for p in r.per_event:
        latency = "approximate" if p.times_approximate else f(p.latency_s, " s")
        lines.append(
            f"| {p.event_id} | {p.camera} | {p.expected} | {'yes' if p.caught else 'NO'} | "
            f"{p.incident_id or '-'} | {latency} |"
        )
    return "\n".join(lines) + "\n"


def write_report(report: ScoreReport, results_dir: Path) -> tuple[Path, Path]:
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = report.generated_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    json_path = results_dir / f"score-{stamp}.json"
    md_path = results_dir / f"score-{stamp}.md"
    json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def load_run(path: Path) -> list[RunEntry]:
    import json

    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
        entries = [
            RunEntry(
                clip=str(e["clip"]),
                camera=str(e["camera"]),
                wall_start=datetime.fromisoformat(e["wall_start"]),
            )
            for e in raw
        ]
    except OSError as exc:
        raise ScoreError(f"{path}: cannot read ({exc.strerror})") from None
    except (ValueError, KeyError, TypeError) as exc:
        raise ScoreError(f"{path}: not a run file ({exc})") from None
    if any(e.wall_start.tzinfo is None for e in entries):
        raise ScoreError(f"{path}: wall_start must be timezone-aware")
    if not entries:
        raise ScoreError(f"{path}: run file has no entries")
    return entries


def labels_for_run(run: Sequence[RunEntry], manifest_path: Path) -> dict[str, Labels]:
    manifest = load_manifest(manifest_path)
    clips = {c.file: c for c in manifest.clips}
    out: dict[str, Labels] = {}
    for entry in run:
        clip = clips.get(entry.clip)
        if clip is None:
            raise ScoreError(f"run clip {entry.clip!r} is not in {manifest_path}; cannot score it")
        out[entry.clip] = load_labels(clip)
    return out


# --- console client ----------------------------------------------------------------


def _noise_from_json(data: Mapping[str, Any]) -> NoiseMetrics:
    return NoiseMetrics(
        motion_triggers=int(data["motion_triggers"]),
        alerts=int(data["alerts"]),
        reviews=int(data["reviews"]),
        dismissed=int(data["dismissed"]),
        motion_only=int(data["motion_only"]),
    )


def fetch_console(
    base_url: str,
    user: str,
    password: str,
    since: datetime,
    until: datetime,
    *,
    transport: httpx.BaseTransport | None = None,
) -> tuple[list[IncidentView], NoiseMetrics]:
    """Log in as the operator; page through every incident updated since `since`."""
    try:
        with httpx.Client(base_url=base_url, timeout=15, transport=transport) as http:
            login = http.post("/login", data={"user": user, "password": password})
            if login.status_code not in (200, 303):
                raise ScoreError(f"console login failed (HTTP {login.status_code})")
            incidents: list[IncidentView] = []
            offset = 0
            while True:
                r = http.get(
                    "/api/v1/incidents",
                    params={"since": since.isoformat(), "limit": PAGE, "offset": offset},
                )
                r.raise_for_status()
                page: list[dict[str, Any]] = r.json()
                incidents += [IncidentView.model_validate(row) for row in page]
                if len(page) < PAGE:
                    break
                offset += PAGE
            n = http.get(
                "/api/v1/metrics/noise",
                params={"since": since.isoformat(), "until": until.isoformat()},
            )
            n.raise_for_status()
            return incidents, _noise_from_json(n.json())
    except httpx.HTTPError as exc:
        raise ScoreError(f"console request failed: {type(exc).__name__}: {exc}") from None
