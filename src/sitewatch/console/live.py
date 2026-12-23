"""Live camera pictures: newest frame per camera, in memory only, never stored or queued."""

import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from sitewatch.clock import Clock
from sitewatch.console.auth import require_site
from sitewatch.console.db import Repository
from sitewatch.console.media import is_jpeg, read_capped
from sitewatch.console.operator_api import ONLINE_WINDOW
from sitewatch.console.session import require_operator

_log = logging.getLogger(__name__)
LIVE_PICTURE_MAX = 512 * 1024
LIVE_MAX_CAMERAS = 64
WATCH_WINDOW = timedelta(seconds=10)
PICTURE_EXPIRY = timedelta(seconds=60)
AUDIT_WINDOW = timedelta(minutes=5)
_CAMERA_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class LiveFull(Exception):
    """A new camera would exceed the per-site cap."""


class LiveStore:
    """(site_id, camera) -> (jpeg, received_at) plus per-site 'watched' marks. Thread-safe."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pictures: dict[tuple[str, str], tuple[bytes, datetime]] = {}
        self._watched: dict[str, datetime] = {}
        self._audited: dict[tuple[str, str], datetime] = {}

    def _purge_locked(self, now: datetime) -> None:
        stale = [k for k, (_, at) in self._pictures.items() if now - at > PICTURE_EXPIRY]
        for k in stale:
            del self._pictures[k]
        for site in [s for s, at in self._watched.items() if now - at > WATCH_WINDOW]:
            del self._watched[site]

    def put(self, site_id: str, camera: str, jpeg: bytes) -> None:
        now = self._clock.now()
        with self._lock:
            self._purge_locked(now)
            key = (site_id, camera)
            if key not in self._pictures:
                count = sum(1 for s, _ in self._pictures if s == site_id)
                if count >= LIVE_MAX_CAMERAS:
                    raise LiveFull(site_id)
            self._pictures[key] = (jpeg, now)

    def get(self, site_id: str, camera: str) -> tuple[bytes, datetime] | None:
        now = self._clock.now()
        with self._lock:
            self._purge_locked(now)
            return self._pictures.get((site_id, camera))

    def ages(self, site_id: str) -> dict[str, float]:
        now = self._clock.now()
        with self._lock:
            self._purge_locked(now)
            return {
                cam: (now - at).total_seconds()
                for (s, cam), (_, at) in self._pictures.items()
                if s == site_id
            }

    def mark_watched(self, site_id: str) -> None:
        with self._lock:
            self._watched[site_id] = self._clock.now()

    def audit_needed(self, operator: str, site_id: str) -> bool:
        """True when this operator has no committed audit mark for this site in the window."""
        now = self._clock.now()
        with self._lock:
            for k in [k for k, at in self._audited.items() if now - at >= AUDIT_WINDOW]:
                del self._audited[k]
            return (operator, site_id) not in self._audited

    def audit_done(self, operator: str, site_id: str) -> None:
        """Remember a committed audit entry. Call only after the write succeeded."""
        with self._lock:
            self._audited[(operator, site_id)] = self._clock.now()

    def watching(self, site_id: str) -> bool:
        now = self._clock.now()
        with self._lock:
            self._purge_locked(now)
            return site_id in self._watched


def _store(request: Request) -> LiveStore:
    return request.app.state.live


def _valid_camera(camera: str) -> str:
    if not _CAMERA_RE.fullmatch(camera):
        raise HTTPException(status_code=422, detail="invalid camera name")
    return camera


# --- ingest (site agents) ----------------------------------------------------------------
ingest_router = APIRouter(prefix="/api/v1/ingest")
Site = Annotated[str, Depends(require_site)]


@ingest_router.get("/live/demand")
def live_demand(site_id: Site, request: Request) -> dict[str, bool]:
    return {"watching": _store(request).watching(site_id)}


@ingest_router.put("/live/{camera}")
async def put_live(camera: str, site_id: Site, request: Request) -> dict[str, bool]:
    _valid_camera(camera)
    if request.headers.get("content-type", "") != "image/jpeg":
        raise HTTPException(status_code=415, detail="content-type must be image/jpeg")
    data = await read_capped(request, LIVE_PICTURE_MAX)
    if not is_jpeg(data):
        raise HTTPException(status_code=415, detail="not a valid image/jpeg file")
    store = _store(request)
    try:
        store.put(site_id, camera, data)
    except LiveFull:
        raise HTTPException(status_code=429, detail="too many live cameras") from None
    return {"watching": store.watching(site_id)}


# --- operator ----------------------------------------------------------------------------
router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_operator)])


@router.get("/live/cameras")
def live_cameras(request: Request) -> dict[str, Any]:
    repo: Repository = request.app.state.repo
    store = _store(request)
    verdicts = repo.open_verdicts_by_camera()
    now = request.app.state.clock.now()
    sites: list[dict[str, Any]] = []
    for s in repo.list_sites():
        # A site box that has gone quiet (same limit as the Sites panel) reports no live state:
        # its last heartbeat is old news, so every camera of it counts as offline.
        beat: datetime | None = s["last_heartbeat_at"]
        quiet = beat is None or now - beat > ONLINE_WINDOW
        status: dict[str, str] = {
            str(c): "offline" if quiet else (str(v) if v in ("online", "offline") else "unknown")
            for c, v in s["cameras"].items()
        }
        ages = store.ages(s["site_id"])
        cameras: list[dict[str, Any]] = []
        for cam in sorted(set(status) | set(ages)):
            verdict, incident_id = verdicts.get((s["site_id"], cam), (None, None))
            cameras.append(
                {
                    "camera": cam,
                    "status": status.get(cam, "unknown"),
                    "age_s": ages.get(cam),
                    "verdict": verdict,
                    "incident_id": incident_id,
                }
            )
        sites.append({"site_id": s["site_id"], "name": s["name"], "cameras": cameras})
    return {"sites": sites}


@router.get("/live/{site_id}/{camera}.jpg")
def live_picture(
    site_id: str, camera: str, request: Request, operator: Annotated[str, Depends(require_operator)]
) -> Response:
    if not _CAMERA_RE.fullmatch(camera):
        raise HTTPException(status_code=404, detail="no live picture")
    store = _store(request)
    repo: Repository = request.app.state.repo
    # Whoever looks at a picture is audited (not only page loads), at most once per operator and
    # site per 5 minutes so the 2 s refresh does not flood the table. Known sites only.
    if any(s["site_id"] == site_id for s in repo.list_sites()) and store.audit_needed(
        operator, site_id
    ):
        # Fail closed: the mark is set only after the entry is committed, and nothing is served
        # if the write fails. Two concurrent first requests may each write one entry (accepted).
        try:
            repo.add_audit(operator, "live_view", detail={"site_id": site_id})
        except Exception:
            _log.warning("live view audit write failed; picture not served")
            raise HTTPException(status_code=503, detail="audit unavailable") from None
        store.audit_done(operator, site_id)
    store.mark_watched(site_id)
    got = store.get(site_id, camera)
    if got is None:
        raise HTTPException(status_code=404, detail="no live picture")
    return Response(content=got[0], media_type="image/jpeg", headers={"Cache-Control": "no-store"})
