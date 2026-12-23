"""Live video: relays Frigate's go2rtc MP4 stream to an operator, never stored or buffered."""

import asyncio
import logging
import re
import threading
from collections.abc import AsyncGenerator
from functools import partial
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from sitewatch.console.db import Repository
from sitewatch.console.live import LiveStore
from sitewatch.console.session import require_operator
from sitewatch.logging_utils import redact_url

_log = logging.getLogger(__name__)
VIDEO_MAX_STREAMS = 8
VIDEO_READ_TIMEOUT_S = 15.0
VIDEO_CONNECT_TIMEOUT_S = 3.0
_CAMERA_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TIMEOUT = httpx.Timeout(
    connect=VIDEO_CONNECT_TIMEOUT_S, read=VIDEO_READ_TIMEOUT_S, write=5.0, pool=3.0
)


class VideoSlots:
    """Counts concurrent relayed streams. Never goes below zero."""

    def __init__(self, limit: int = VIDEO_MAX_STREAMS) -> None:
        self._limit = limit
        self._used = 0
        self._lock = threading.Lock()

    @property
    def in_use(self) -> int:
        with self._lock:
            return self._used

    def acquire(self) -> bool:
        with self._lock:
            if self._used >= self._limit:
                return False
            self._used += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._used = max(0, self._used - 1)


class VideoRelay:
    """The shared upstream HTTP client (created on first use, closed at shutdown)."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None) -> None:
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport, timeout=_TIMEOUT)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


async def relay_stream(resp: httpx.Response, slots: VideoSlots) -> AsyncGenerator[bytes]:
    """Yield the upstream body chunk by chunk. Always closes it and frees the slot, also when
    the browser goes away (generator closed or cancelled) or the upstream stalls or fails."""
    try:
        async for chunk in resp.aiter_raw():
            yield chunk
    except httpx.HTTPError as exc:
        _log.warning("video relay upstream failed mid-stream: %s", type(exc).__name__)
    finally:
        try:
            await resp.aclose()
        finally:
            slots.release()


router = APIRouter(prefix="/api/v1/video", dependencies=[Depends(require_operator)])


@router.get("/config")
def video_config(request: Request) -> dict[str, bool]:
    return {"enabled": bool(request.app.state.settings.video_relay_url)}


@router.get("/{site_id}/{camera}.mp4")
async def video_stream(
    site_id: str, camera: str, request: Request, operator: Annotated[str, Depends(require_operator)]
) -> StreamingResponse:
    state: Any = request.app.state
    repo: Repository = state.repo
    if not _CAMERA_RE.fullmatch(camera):
        raise HTTPException(status_code=404, detail="no such camera")
    site = next((s for s in repo.list_sites() if s["site_id"] == site_id), None)
    if site is None or camera not in site["cameras"]:
        raise HTTPException(status_code=404, detail="no such camera")
    relay_url: str = state.settings.video_relay_url
    if not relay_url:
        raise HTTPException(status_code=503, detail="live video is not configured")
    audit: LiveStore = state.video_audit
    if audit.audit_needed(operator, site_id):
        # Fail closed: marked only after the entry is committed; no video if the write fails.
        try:
            await asyncio.to_thread(
                partial(repo.add_audit, operator, "live_video", detail={"site_id": site_id})
            )
        except Exception:
            _log.warning("live video audit write failed; video not served")
            raise HTTPException(status_code=503, detail="audit unavailable") from None
        audit.audit_done(operator, site_id)
    slots: VideoSlots = state.video_slots
    if not slots.acquire():
        raise HTTPException(status_code=429, detail="too many live videos")
    relay: VideoRelay = state.video_relay
    url = f"{relay_url}/api/stream.mp4"
    resp: httpx.Response | None = None
    try:
        client = relay.client()
        req = client.build_request("GET", url, params={"src": camera})
        resp = await client.send(req, stream=True)
        if resp.status_code != 200:
            raise httpx.HTTPStatusError("bad status", request=req, response=resp)
    except httpx.HTTPError as exc:
        _log.warning("video relay %s failed: %s", redact_url(url), type(exc).__name__)
        if resp is not None:
            await resp.aclose()
        slots.release()
        raise HTTPException(status_code=502, detail="video source unavailable") from None
    except BaseException:
        if resp is not None:
            await resp.aclose()
        slots.release()
        raise
    return StreamingResponse(
        relay_stream(resp, slots), media_type="video/mp4", headers={"Cache-Control": "no-store"}
    )
