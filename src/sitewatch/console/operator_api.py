"""Guard-facing API: queue, incident detail/media, actions, audit, metrics, SSE stream."""

import asyncio
import dataclasses
import io
import json
import re
import zipfile
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from sitewatch.clock import Clock
from sitewatch.console.archive import ArchiveStatus
from sitewatch.console.db import (
    HandledIncident,
    NoiseMetrics,
    Outcome,
    Repository,
    StoredIncident,
    StoredMedia,
    local_day,
)
from sitewatch.console.events import EventBus
from sitewatch.console.evidence import MEDIA, build_evidence_zip, evidence_filename
from sitewatch.console.media import validate_incident_id
from sitewatch.console.session import COOKIE_NAME, SessionManager, csrf_guard, require_operator
from sitewatch.console.settings import (
    DEFAULT_WINDOW_HOURS,
    RETENTION_DAYS,
    ConsoleSettings,
    SiteRecord,
)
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
# U+2028 / U+2029 are line breaks: kept as a plain \n, as a typed newline is.
_UNICODE_BREAKS = re.compile("[\u2028\u2029]")
# Archive page (A4): calendar days are YYYY-MM-DD only (no timestamps, no short forms).
_DAY_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
ARCHIVE_MAX_RANGE_DAYS = 366  # one Year view, leap years included
ARCHIVE_VIEWED = "archive viewed"
# One "archive viewed" row per operator and incident within this time: one page view fetches the
# detail, the history and the media (video in many range requests), and the Alerts page reloads
# the detail on live updates and reconnects.
ARCHIVE_VIEW_DEDUP = timedelta(minutes=10)
# Access-log rows, not actions on the incident: left out of its action history.
EVIDENCE_DOWNLOADED = "evidence downloaded"
HISTORY_EXCLUDED = (ARCHIVE_VIEWED, EVIDENCE_DOWNLOADED)
NO_STORE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
Day = Annotated[str, Query(pattern=_DAY_PATTERN)]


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
        # Windows use the console's real receive time, never the site's (maybe demo) clock,
        # and include now: since <= first_received_at <= now.
        since = now - timedelta(hours=hours)
        m = repo.noise_metrics(
            site_id, since, now, time_column="first_received_at", include_until=True
        )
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


def _site_names(repo: Repository) -> dict[str, str]:
    return {s["site_id"]: s["name"] for s in repo.list_sites()}


def handled_item(h: HandledIncident, names: dict[str, str]) -> dict[str, Any]:
    """One row of "Recently handled" (and, with more keys, of an Archive day list)."""
    inc = h.incident
    return {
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


@router.get("/handled")
def list_handled(request: Request, limit: Limit = 100) -> dict[str, Any]:
    """The Alerts page's "Recently handled" list: acknowledged and false-alarm incidents that
    have not moved to the archive yet, newest handled first."""
    repo = _repo(request)
    names = _site_names(repo)
    return {"items": [handled_item(h, names) for h in repo.recently_handled(limit)]}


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


def audit_archived_access(
    repo: Repository, operator: str, inc: StoredIncident, now: datetime
) -> bool:
    """Record that an operator viewed an archived incident (detail, history or media). Decided
    on the server only, so no client can switch it off. At most one row per (operator,
    incident) within ARCHIVE_VIEW_DEDUP. False when nothing was written (live, or deduplicated)."""
    if inc.archived_at is None:
        return False
    return repo.record_archive_view(
        operator,
        inc.incident_id,
        {"site_id": inc.site_id, "day": inc.local_day},
        now,
        ARCHIVE_VIEW_DEDUP,
    )


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, request: Request, user: Operator) -> dict[str, Any]:
    """The incident detail. Opening an archived incident is audited (``audit_archived_access``)."""
    validate_incident_id(incident_id)
    repo = _repo(request)
    inc = repo.get_incident(incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="incident not found")
    out = _incidents_json(repo, [inc])[0]
    out["archived"] = inc.archived_at is not None
    out["local_day"] = inc.local_day
    audit_archived_access(repo, user, inc, _clock(request).now())
    return out


@router.get("/incidents/{incident_id}/history")
def incident_history(incident_id: str, request: Request, user: Operator) -> dict[str, Any]:
    """The incident's action history from the audit trail, oldest first (no view rows)."""
    validate_incident_id(incident_id)
    repo = _repo(request)
    inc = repo.get_incident(incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="incident not found")
    audit_archived_access(repo, user, inc, _clock(request).now())
    rows = repo.incident_history(incident_id, exclude=HISTORY_EXCLUDED)
    return {"items": [audit_json(e) for e in rows]}


def stored_media_path(request: Request, media: StoredMedia) -> Path | None:
    """The media file, only if it is a file inside media_dir (live) or archive_dir (archived,
    A2). None for anything else: a missing file or a recorded path outside both stores."""
    roots = [Path(request.app.state.media_dir).resolve()]
    roots.append(Path(request.app.state.archive_dir).resolve())
    path = Path(media.path).resolve()
    if not any(path.is_relative_to(r) and path != r for r in roots) or not path.is_file():
        return None
    return path


def media_response(
    request: Request,
    incident_id: str,
    kind: str,
    content_type: str,
    *,
    operator: str | None = None,
) -> FileResponse:
    """Serve an incident's snapshot or clip. ``operator``: the signed-in account, whose view of
    an archived incident is audited (the enricher's service key passes none)."""
    validate_incident_id(incident_id)
    repo = _repo(request)
    media = repo.get_media(incident_id, kind)
    path = None if media is None else stored_media_path(request, media)
    if path is None:
        raise HTTPException(status_code=404, detail="media not found")
    if operator is not None:
        inc = repo.get_incident(incident_id)
        if inc is not None:
            audit_archived_access(repo, operator, inc, _clock(request).now())
    return FileResponse(path, media_type=content_type, headers=NO_STORE)


@router.get("/incidents/{incident_id}/snapshot")
def get_snapshot(incident_id: str, request: Request, user: Operator) -> FileResponse:
    return media_response(request, incident_id, "snapshot", "image/jpeg", operator=user)


@router.get("/incidents/{incident_id}/clip")
def get_clip(incident_id: str, request: Request, user: Operator) -> FileResponse:
    return media_response(request, incident_id, "clip", "video/mp4", operator=user)


@router.get("/incidents/{incident_id}/evidence.zip")
def download_evidence(incident_id: str, request: Request, user: Operator) -> Response:
    """The evidence zip (A5), for live and archived incidents. Each download writes its own
    ``evidence downloaded`` row (no de-duplication). A recorded file that is gone is named as
    missing on the sheet; the download still succeeds."""
    validate_incident_id(incident_id)
    repo = _repo(request)
    inc = repo.get_incident(incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="incident not found")
    site = next((s for s in repo.list_sites() if s["site_id"] == inc.site_id), None)
    site_name = str(site["name"]) if site is not None else inc.site_id
    timezone = str(site["timezone"]) if site is not None and site["timezone"] else "UTC"
    paths: dict[str, Path | None] = {}
    missing: list[str] = []
    for kind in MEDIA:
        media = repo.get_media(incident_id, kind)
        paths[kind] = None if media is None else stored_media_path(request, media)
        if media is not None and paths[kind] is None:
            missing.append(kind)
    now = _clock(request).now()
    data = build_evidence_zip(
        inc,
        site_name,
        timezone,
        repo.incident_history(incident_id, exclude=HISTORY_EXCLUDED),
        paths["snapshot"],
        paths["clip"],
        missing=missing,
        generated_at=now,
        generated_by=user,
    )
    # What the zip really holds (a file can vanish between the check and the read).
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        files: dict[str, dict[str, Any]] = json.loads(zf.read("details.json"))["files"]
    detail = {
        "site_id": inc.site_id,
        "day": inc.local_day,
        "archived": inc.archived_at is not None,
        "files": [f["name"] for f in files.values() if f["included"]],
        "missing": [k for k, f in files.items() if not f["included"] and f["state"] != "not saved"],
        "bytes": len(data),
    }
    repo.add_audit(user, EVIDENCE_DOWNLOADED, incident_id, detail, now)
    filename = evidence_filename(inc, timezone)
    return Response(
        content=data,
        media_type="application/zip",
        headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{filename}"'},
    )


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
        note=_CONTROL_CHARS.sub("", _UNICODE_BREAKS.sub("\n", body.note)),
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


# --- archive page (A4) ---------------------------------------------------------------


def archive_today(repo: Repository, now: datetime) -> date:
    """The calendar's today: the latest site-local date over the known sites (so a site ahead
    of the others is not cut off); UTC when there are no sites."""
    zones = [s["timezone"] for s in repo.list_sites()] or [None]
    return max(date.fromisoformat(local_day(now, tz)) for tz in zones)


def _parse_day(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} is not a valid date") from None


@router.get("/archive/days")
def archive_days(
    request: Request,
    first: Annotated[str, Query(alias="from", pattern=_DAY_PATTERN)],
    to: Day,
    site: str | None = None,
) -> dict[str, Any]:
    """Archived incidents per site-local day, split by verdict. ``from`` is clamped to the
    oldest kept day (today - RETENTION_DAYS); a range over 366 days is refused."""
    start, end = _parse_day(first, "from"), _parse_day(to, "to")
    if end < start:
        raise HTTPException(status_code=422, detail="to is before from")
    repo = _repo(request)
    oldest = archive_today(repo, _clock(request).now()) - timedelta(days=RETENTION_DAYS)
    start = max(start, oldest)
    if (end - start).days + 1 > ARCHIVE_MAX_RANGE_DAYS:
        raise HTTPException(status_code=422, detail="range is longer than 366 days")
    if end < start:
        return {"days": []}
    return {"days": repo.archive_day_counts(start.isoformat(), end.isoformat(), site)}


@router.get("/archive/day/{day}")
def archive_day(
    request: Request,
    day: Annotated[str, PathParam(pattern=_DAY_PATTERN)],
    site: str | None = None,
    dismissed: Annotated[int, Query(ge=0, le=1)] = 0,
) -> dict[str, Any]:
    """One day's archived incidents, in arrival order. DISMISSED only with ``dismissed=1``."""
    the_day = _parse_day(day, "day").isoformat()
    repo = _repo(request)
    names = _site_names(repo)
    items: list[dict[str, Any]] = []
    for h in repo.archived_on_day(the_day, site, include_dismissed=bool(dismissed)):
        item = handled_item(h, names)
        item["first_received_at"] = _iso(h.incident.first_received_at)
        item["started_at"] = _iso(h.incident.started_at)
        item["local_day"] = h.incident.local_day
        item["reasons"] = h.incident.reasons
        items.append(item)
    return {"items": items}


@router.get("/archive/status")
def archive_status(request: Request) -> dict[str, Any]:
    """The Archive page's banner, "Space used" and the calendar's range."""
    status: ArchiveStatus = request.app.state.archive.status()
    today = archive_today(_repo(request), _clock(request).now())
    return {
        "bytes_used": status.bytes_used,
        "last_error": status.last_error,
        "last_pass_at": _iso(status.last_pass_at),
        "oldest_day": (today - timedelta(days=RETENTION_DAYS)).isoformat(),
        "today": today.isoformat(),
    }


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
    records: dict[str, SiteRecord] = getattr(request.app.state, "site_records", {})
    return await asyncio.to_thread(
        build_setup_seed, settings.setup_sites_dir, settings.setup_templates_dir, snapshots, records
    )
