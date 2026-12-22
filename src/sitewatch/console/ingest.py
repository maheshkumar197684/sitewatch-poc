"""Authenticated, idempotent ingest routes used by site agents."""

from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from sitewatch.clock import Clock
from sitewatch.console.auth import require_site
from sitewatch.console.db import Repository, UpsertResult
from sitewatch.console.events import EventBus
from sitewatch.console.media import (
    CLIP_MAX,
    SNAPSHOT_MAX,
    is_jpeg,
    is_mp4,
    read_capped,
    store_media,
    validate_incident_id,
)
from sitewatch.console.notify import Notifier
from sitewatch.contracts import Heartbeat, IncidentUpsert, MotionTriggerBatch, Verdict

router = APIRouter(prefix="/api/v1/ingest")
Site = Annotated[str, Depends(require_site)]

# Plausibility window for timestamps the console stores, relative to the console clock.
# 2 days ahead covers a site agent on a DemoClock (shifted site time); 30 days back covers
# outbox replay after a long outage. Out-of-window values are NOT rejected (that could drop a
# possible intruder because a site clock is wrong, R39): they are clamped to the receive time
# and the incident is flagged `clock_skew` and audited.
MAX_FUTURE = timedelta(days=2)
MAX_PAST = timedelta(days=30)
_INCIDENT_TIME_FIELDS = ("started_at", "updated_at", "ended_at", "condition_met_at")


def implausible(now: datetime, value: datetime) -> bool:
    return value > now + MAX_FUTURE or value < now - MAX_PAST


def clamp_incident_times(
    body: IncidentUpsert, now: datetime
) -> tuple[IncidentUpsert, dict[str, str]]:
    """Returns the body with implausible times set to `now`, and {field: original ISO}."""
    clamped: dict[str, str] = {}
    for name in _INCIDENT_TIME_FIELDS:
        value: datetime | None = getattr(body, name)
        if value is not None and implausible(now, value):
            clamped[name] = value.isoformat()
    if not clamped:
        return body, clamped
    return body.model_copy(update=dict.fromkeys(clamped, now)), clamped


def _repo(request: Request) -> Repository:
    return request.app.state.repo


def _bus(request: Request) -> EventBus:
    return request.app.state.bus


def _clock(request: Request) -> Clock:
    return request.app.state.clock


def _notifier(request: Request) -> Notifier:
    return request.app.state.notifier


@router.put("/incidents/{incident_id}")
def put_incident(
    incident_id: str, body: IncidentUpsert, site_id: Site, request: Request
) -> dict[str, bool]:
    validate_incident_id(incident_id)
    if body.incident_id != incident_id:
        raise HTTPException(status_code=422, detail="incident_id mismatch")
    if body.site_id != site_id:
        raise HTTPException(status_code=403, detail="site mismatch")
    now = _clock(request).now()
    body, clamped = clamp_incident_times(body, now)
    repo = _repo(request)
    result = repo.upsert_incident(body, now, clamped=clamped)
    if result is UpsertResult.FORBIDDEN:
        raise HTTPException(status_code=403, detail="incident belongs to another site")
    applied = result is UpsertResult.APPLIED
    if applied:
        stored = repo.get_incident(incident_id)
        _bus(request).publish(
            "incident",
            {
                "incident_id": incident_id,
                "site_id": site_id,
                "verdict": stored.verdict.value if stored else body.verdict.value,
                "status": stored.status if stored else None,
            },
        )
        # Phone push: once, for the upsert that first stored the incident as ALERT (R37).
        notifier = _notifier(request)
        if (
            notifier.enabled
            and stored is not None
            and stored.verdict is Verdict.ALERT
            and repo.claim_push(incident_id, now)
        ):
            notifier.alert(incident_id, site_id)  # only schedules; never blocks ingest
    return {"applied": applied}


async def _put_media(
    request: Request,
    incident_id: str,
    site_id: str,
    *,
    kind: str,
    content_type: str,
    limit: int,
    filename: str,
) -> dict[str, Any]:
    validate_incident_id(incident_id)
    repo = _repo(request)
    existing = repo.get_incident(incident_id)
    owner = existing.site_id if existing is not None else repo.media_owner(incident_id)
    if owner is not None and owner != site_id:
        raise HTTPException(status_code=403, detail="incident belongs to another site")
    ctype = request.headers.get("content-type", "")
    if ctype != content_type:
        raise HTTPException(status_code=415, detail=f"content-type must be {content_type}")
    data = await read_capped(request, limit)
    ok = is_jpeg(data) if kind == "snapshot" else is_mp4(data)
    if not ok:
        raise HTTPException(status_code=415, detail=f"not a valid {content_type} file")
    media_dir = request.app.state.media_dir
    path = await run_in_threadpool(store_media, media_dir, site_id, incident_id, filename, data)
    if not await run_in_threadpool(
        repo.save_media, incident_id, site_id, kind, str(path), len(data)
    ):
        raise HTTPException(status_code=403, detail="incident belongs to another site")
    _bus(request).publish("media", {"incident_id": incident_id, "site_id": site_id, "kind": kind})
    if kind == "snapshot":
        _notifier(request).snapshot_stored(incident_id)
    return {"stored": True, "bytes": len(data)}


@router.put("/incidents/{incident_id}/snapshot")
async def put_snapshot(incident_id: str, site_id: Site, request: Request) -> dict[str, Any]:
    return await _put_media(
        request,
        incident_id,
        site_id,
        kind="snapshot",
        content_type="image/jpeg",
        limit=SNAPSHOT_MAX,
        filename="snapshot.jpg",
    )


@router.put("/incidents/{incident_id}/clip")
async def put_clip(incident_id: str, site_id: Site, request: Request) -> dict[str, Any]:
    return await _put_media(
        request,
        incident_id,
        site_id,
        kind="clip",
        content_type="video/mp4",
        limit=CLIP_MAX,
        filename="clip.mp4",
    )


@router.post("/heartbeats")
def post_heartbeat(body: Heartbeat, site_id: Site, request: Request) -> dict[str, bool]:
    if body.site_id != site_id:
        raise HTTPException(status_code=403, detail="site mismatch")
    # Never rejected for its clock: last_heartbeat_at uses the console clock (the site stays
    # online) and the skew sent_at - now is stored and shown on the Sites panel.
    result = _repo(request).record_heartbeat(body, _clock(request).now())
    _bus(request).publish(
        "site",
        {
            "site_id": site_id,
            "cameras": body.cameras,
            "config_version": body.config_version,
            "config_error": body.config_error,
            "config_changed": result.config_version_changed or result.config_error_changed,
        },
    )
    return {"ok": True}


@router.post("/motion")
def post_motion(body: MotionTriggerBatch, site_id: Site, request: Request) -> dict[str, int]:
    if body.site_id != site_id:
        raise HTTPException(status_code=403, detail="site mismatch")
    now = _clock(request).now()
    # Never drop a batch for a skewed clock: only the implausible trigger times are clamped.
    times = [now if implausible(now, t) else t for t in body.trigger_times]
    if times != body.trigger_times:
        body = body.model_copy(update={"trigger_times": times})
    inserted = _repo(request).add_motion(body)
    if inserted:
        _bus(request).publish("metrics", {"site_id": site_id, "motion_added": inserted})
    return {"inserted": inserted}
