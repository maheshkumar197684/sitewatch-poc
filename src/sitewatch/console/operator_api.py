"""Guard-facing API: queue, incident detail/media, actions, audit, metrics, SSE stream."""

import asyncio
import dataclasses
import json
import re
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from sitewatch.clock import Clock
from sitewatch.console.db import NoiseMetrics, Outcome, Repository, StoredIncident
from sitewatch.console.events import EventBus
from sitewatch.console.media import validate_incident_id
from sitewatch.console.session import COOKIE_NAME, SessionManager, csrf_guard, require_operator
from sitewatch.console.settings import DEFAULT_WINDOW_HOURS, ConsoleSettings, SiteRecord
from sitewatch.console.setup_mockup import build_setup_seed
from sitewatch.contracts import Verdict

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_operator)])
Operator = Annotated[str, Depends(require_operator)]
Limit = Annotated[int, Query(ge=1, le=500)]

ONLINE_WINDOW = timedelta(seconds=90)
CLOCK_SKEW_LIMIT_S = 300.0  # a site clock more than 5 min off is flagged on the Sites panel
NOISE_DEFAULT_WINDOW = timedelta(hours=12)
SSE_PING_SECONDS = 15
SSE_TICK_SECONDS = 15.0
FALSE_ALARM_REASONS = (
    "insect/spider",
    "animal",
    "weather",
    "lights/shadows",
    "vegetation",
    "authorized person",
    "other",
)
_STATUS_FOR_ACTION = {
    "acknowledge": "acknowledged",
    "escalate": "escalated",
    "false_alarm": "false_alarm",
}
_STATUSES = frozenset({"open", "acknowledged", "escalated", "false_alarm", "auto_closed"})
_CONTROL_CHARS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def _repo(request: Request) -> Repository:
    return request.app.state.repo


def _clock(request: Request) -> Clock:
    return request.app.state.clock


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def incident_json(inc: StoredIncident, kinds: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in dataclasses.fields(inc):
        v = getattr(inc, f.name)
        if isinstance(v, datetime):
            v = v.isoformat()
        elif isinstance(v, Verdict):
            v = v.value
        out[f.name] = v
    out["has_snapshot"] = "snapshot" in kinds
    out["has_clip"] = "clip" in kinds
    return out


def audit_json(entry: dict[str, Any]) -> dict[str, Any]:
    return {**entry, "at": entry["at"].isoformat()}


def _incidents_json(repo: Repository, rows: list[StoredIncident]) -> list[dict[str, Any]]:
    kinds = repo.media_kinds([r.incident_id for r in rows])
    return [incident_json(r, kinds.get(r.incident_id, set())) for r in rows]


def site_windows(request: Request, repo: Repository) -> dict[str, int]:
    """site_id -> live window hours for every known site; a site no longer in sites.yaml
    keeps the 24-hour default."""
    records: dict[str, SiteRecord] = getattr(request.app.state, "site_records", {})
    out: dict[str, int] = {}
    for s in repo.list_sites():
        record = records.get(s["site_id"])
        out[s["site_id"]] = record.live_window_hours if record is not None else DEFAULT_WINDOW_HOURS
    return out


def site_window_metrics(repo: Repository, windows: dict[str, int], now: datetime) -> NoiseMetrics:
    """The header counts: each site counted over its own live window, then summed."""
    total = NoiseMetrics()
    for site_id, hours in windows.items():
        # Windows use the console's real receive time, never the site's (maybe demo) clock.
        since = now - timedelta(hours=hours)
        m = repo.noise_metrics(site_id, since, now, time_column="first_received_at")
        total.motion_triggers += m.motion_triggers
        total.alerts += m.alerts
        total.reviews += m.reviews
        total.dismissed += m.dismissed
        total.motion_only += m.motion_only
        total.by_site[site_id] = m
    return total


def _parse_verdicts(raw: str | None) -> list[Verdict] | None:
    if raw is None or raw == "":
        return None
    out: list[Verdict] = []
    for part in raw.split(","):
        try:
            out.append(Verdict(part.strip()))
        except ValueError:
            raise HTTPException(status_code=422, detail=f"unknown verdict: {part!r}") from None
    return out


# --- sites / queue -----------------------------------------------------------------


@router.get("/sites")
def list_sites(request: Request) -> list[dict[str, Any]]:
    repo, now = _repo(request), _clock(request).now()
    counts = repo.open_incident_counts()
    records: dict[str, SiteRecord] = getattr(request.app.state, "site_records", {})
    out: list[dict[str, Any]] = []
    for s in repo.list_sites():
        beat: datetime | None = s["last_heartbeat_at"]
        record = records.get(s["site_id"])
        out.append(
            {
                "site_id": s["site_id"],
                "name": s["name"],
                "site_type": s["site_type"],
                "timezone": s["timezone"],
                "last_heartbeat_at": _iso(beat),
                "online": beat is not None and now - beat <= ONLINE_WINDOW,
                "cameras": s["cameras"],
                "config_version": s["config_version"],
                "config_error": s["config_error"],
                "clock_skew_s": s["clock_skew_s"],
                "clock_skew": s["clock_skew_s"] is not None
                and abs(s["clock_skew_s"]) > CLOCK_SKEW_LIMIT_S,
                "open_incidents": counts.get(s["site_id"], 0),
                # A site no longer in sites.yaml keeps the 24-hour default.
                "live_window_hours": (
                    record.live_window_hours if record is not None else DEFAULT_WINDOW_HOURS
                ),
                "package": record.package if record is not None else None,
                "window_error": record.window_error if record is not None else None,
            }
        )
    return out


@router.get("/incidents")
def list_incidents(
    request: Request,
    status: str | None = None,
    verdict: str | None = None,
    site_id: str | None = None,
    since: datetime | None = None,
    limit: Limit = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[dict[str, Any]]:
    if status is not None and status not in _STATUSES:
        raise HTTPException(status_code=422, detail="unknown status")
    repo = _repo(request)
    rows = repo.query_incidents(
        status=status,
        verdicts=_parse_verdicts(verdict),
        site_id=site_id,
        since=_aware(since),
        archived=False,  # archived incidents live on the Archive page only
        limit=limit,
        offset=offset,
    )
    return _incidents_json(repo, rows)


@router.get("/handled")
def list_handled(request: Request, limit: Limit = 100) -> dict[str, Any]:
    """The Alerts page's "Recently handled" list: acknowledged and false-alarm incidents that
    have not moved to the archive yet, newest handled first."""
    repo = _repo(request)
    names = {s["site_id"]: s["name"] for s in repo.list_sites()}
    items: list[dict[str, Any]] = []
    for h in repo.recently_handled(limit):
        inc = h.incident
        items.append(
            {
                "incident_id": inc.incident_id,
                "site_id": inc.site_id,
                "site_name": names.get(inc.site_id, inc.site_id),
                "camera": inc.camera,
                "verdict": inc.verdict.value,
                "status": inc.status,
                "reason": h.reason,
                "handled_at": _iso(inc.handled_at),
                "handled_by": h.handled_by,
                "description": inc.description,
            }
        )
    return {"items": items}


@router.get("/dismissed")
def list_dismissed(
    request: Request,
    site_id: str | None = None,
    since: datetime | None = None,
    limit: Limit = 100,
) -> list[dict[str, Any]]:
    repo = _repo(request)
    rows = repo.query_incidents(
        verdicts=[Verdict.DISMISSED], site_id=site_id, since=_aware(since), limit=limit
    )
    return _incidents_json(repo, rows)


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, request: Request) -> dict[str, Any]:
    validate_incident_id(incident_id)
    repo = _repo(request)
    inc = repo.get_incident(incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="incident not found")
    out = _incidents_json(repo, [inc])[0]
    out["archived"] = inc.archived_at is not None
    out["local_day"] = inc.local_day
    return out


def media_response(
    request: Request, incident_id: str, kind: str, content_type: str
) -> FileResponse:
    validate_incident_id(incident_id)
    media = _repo(request).get_media(incident_id, kind)
    if media is None:
        raise HTTPException(status_code=404, detail="media not found")
    # Live media sits under media_dir, archived media under archive_dir (A2); nothing else.
    roots = [Path(request.app.state.media_dir).resolve()]
    roots.append(Path(request.app.state.archive_dir).resolve())
    path = Path(media.path).resolve()
    if not any(path.is_relative_to(r) and path != r for r in roots) or not path.is_file():
        raise HTTPException(status_code=404, detail="media not found")
    return FileResponse(
        path,
        media_type=content_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/incidents/{incident_id}/snapshot")
def get_snapshot(incident_id: str, request: Request) -> FileResponse:
    return media_response(request, incident_id, "snapshot", "image/jpeg")


@router.get("/incidents/{incident_id}/clip")
def get_clip(incident_id: str, request: Request) -> FileResponse:
    return media_response(request, incident_id, "clip", "video/mp4")


# --- actions -----------------------------------------------------------------------


class ActionBody(BaseModel):
    action: Literal["acknowledge", "escalate", "false_alarm"]
    note: str = Field(default="", max_length=500)
    reason: str | None = None
    # R47: the verdict shown to the guard when they chose the action. Required: the only
    # client is our own UI, and an action without it could land on an unseen raise.
    seen_verdict: Verdict
    # The incident that seen_verdict belongs to; must equal the URL's id. Without it, a client
    # that sent another incident's (higher) verdict would pass the gate for an incident the
    # guard never saw. A lower stale verdict is already safe: it gets 409.
    seen_incident_id: str = Field(max_length=200)


@router.post("/incidents/{incident_id}/actions", dependencies=[Depends(csrf_guard)])
def post_action(
    incident_id: str, body: ActionBody, request: Request, user: Operator
) -> dict[str, Any]:
    validate_incident_id(incident_id)
    if body.seen_incident_id != incident_id:
        raise HTTPException(
            status_code=422, detail="seen_incident_id does not match the incident in the URL"
        )
    reason: str | None = None
    if body.action == "false_alarm":
        if body.reason not in FALSE_ALARM_REASONS:
            raise HTTPException(status_code=422, detail="false_alarm requires a valid reason")
        reason = body.reason
    repo = _repo(request)
    outcome, _prev = repo.apply_guard_action(
        incident_id,
        action=body.action,
        new_status=_STATUS_FOR_ACTION[body.action],
        actor=user,
        note=_CONTROL_CHARS.sub("", body.note),
        reason=reason,
        seen_verdict=body.seen_verdict,
    )
    if outcome is Outcome.NOT_FOUND:
        raise HTTPException(status_code=404, detail="incident not found")
    if outcome is Outcome.ARCHIVED:
        raise HTTPException(status_code=409, detail="incident is archived")
    if outcome is Outcome.CONFLICT:
        raise HTTPException(status_code=409, detail="incident is auto-closed")
    if outcome is Outcome.VERDICT_CHANGED:
        current = repo.get_incident(incident_id)
        verdict = current.verdict.value if current is not None else "a higher verdict"
        raise HTTPException(
            status_code=409,
            detail={
                "code": "verdict_changed",
                "verdict": verdict,
                "message": f"Verdict changed to {verdict} — review again.",
            },
        )
    inc = repo.get_incident(incident_id)
    assert inc is not None
    bus: EventBus = request.app.state.bus
    bus.publish(
        "incident",
        {
            "incident_id": incident_id,
            "site_id": inc.site_id,
            "verdict": inc.verdict.value,
            "status": inc.status,
        },
    )
    return _incidents_json(repo, [inc])[0]


# --- audit / metrics ------------------------------------------------------------------


@router.get("/audit")
def list_audit(
    request: Request, since: datetime | None = None, limit: Limit = 200
) -> list[dict[str, Any]]:
    return [audit_json(e) for e in _repo(request).list_audit(limit, _aware(since))]


@router.get("/metrics/noise")
def noise(
    request: Request,
    site_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    window: Literal["site"] | None = None,
) -> dict[str, Any]:
    """Noise counts. Default: the last 12 hours. ``window=site`` (the page header): each site
    over its own live window, ending now; since, until and site_id are then ignored."""
    now = _clock(request).now()
    if window == "site":
        repo = _repo(request)
        return dataclasses.asdict(site_window_metrics(repo, site_windows(request, repo), now))
    until = _aware(until) or now
    since = _aware(since) or (now - NOISE_DEFAULT_WINDOW)
    return dataclasses.asdict(_repo(request).noise_metrics(site_id, since, until))


# --- live stream ----------------------------------------------------------------------


async def event_stream(
    bus: EventBus, still_valid: Callable[[], bool], tick: float = SSE_TICK_SECONDS
) -> AsyncGenerator[dict[str, str]]:
    """SSE payloads. Re-verifies the session on every event and every `tick` seconds and ends
    the stream once it is invalid. The subscription is closed from inside this generator (see
    Task 8 review: Subscription.close() cannot wake an iterator waiting in another task)."""
    sub = bus.subscribe()
    try:
        while still_valid():
            try:
                ev = await asyncio.wait_for(sub.__anext__(), timeout=tick)
            except TimeoutError:
                continue
            except StopAsyncIteration:
                return
            if not still_valid():
                return
            yield {"event": ev.kind, "data": json.dumps(ev.data)}
    finally:
        sub.close()


@router.get("/stream")
async def stream(request: Request) -> EventSourceResponse:
    bus: EventBus = request.app.state.bus
    sessions: SessionManager = request.app.state.sessions
    token = request.cookies.get(COOKIE_NAME)
    user = request.app.state.settings.operator_user

    def still_valid() -> bool:
        return sessions.verify(token) == user

    return EventSourceResponse(event_stream(bus, still_valid), ping=SSE_PING_SECONDS)


@router.get("/mockup/setup")
async def mockup_setup(request: Request) -> dict[str, object]:
    """Read-only seed for the setup mockup: the real sites, cameras and rules."""
    settings: ConsoleSettings = request.app.state.settings
    snapshots = await asyncio.to_thread(_repo(request).latest_snapshot_by_camera)
    return await asyncio.to_thread(
        build_setup_seed, settings.setup_sites_dir, settings.setup_templates_dir, snapshots
    )
