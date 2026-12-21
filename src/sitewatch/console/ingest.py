"""Authenticated, idempotent ingest routes used by site agents."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from sitewatch.clock import Clock
from sitewatch.console.auth import require_site
from sitewatch.console.db import Repository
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
from sitewatch.contracts import Heartbeat, IncidentUpsert, MotionTriggerBatch

router = APIRouter(prefix="/api/v1/ingest")
Site = Annotated[str, Depends(require_site)]


def _repo(request: Request) -> Repository:
    return request.app.state.repo


def _bus(request: Request) -> EventBus:
    return request.app.state.bus


def _clock(request: Request) -> Clock:
    return request.app.state.clock


@router.put("/incidents/{incident_id}")
def put_incident(
    incident_id: str, body: IncidentUpsert, site_id: Site, request: Request
) -> dict[str, bool]:
    validate_incident_id(incident_id)
    if body.incident_id != incident_id:
        raise HTTPException(status_code=422, detail="incident_id mismatch")
    if body.site_id != site_id:
        raise HTTPException(status_code=403, detail="site mismatch")
    repo = _repo(request)
    existing = repo.get_incident(incident_id)
    if existing is not None and existing.site_id != site_id:
        raise HTTPException(status_code=403, detail="incident belongs to another site")
    owner = repo.media_owner(incident_id)
    if owner is not None and owner != site_id:
        raise HTTPException(status_code=403, detail="incident belongs to another site")
    applied = repo.upsert_incident(body, _clock(request).now())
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
    path = await run_in_threadpool(store_media, media_dir, incident_id, filename, data)
    await run_in_threadpool(repo.save_media, incident_id, site_id, kind, str(path), len(data))
    _bus(request).publish("media", {"incident_id": incident_id, "site_id": site_id, "kind": kind})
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
    inserted = _repo(request).add_motion(body)
    if inserted:
        _bus(request).publish("metrics", {"site_id": site_id, "motion_added": inserted})
    return {"inserted": inserted}
