"""Live video: relays Frigate's go2rtc MP4 stream to an operator, never stored or buffered."""

import asyncio
import logging
import re
import threading
import time
from collections.abc import AsyncGenerator, Callable, MutableMapping
from functools import partial
from typing import Annotated, Any

import anyio
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from sitewatch.console.db import Repository
from sitewatch.console.live import LiveStore
from sitewatch.console.session import COOKIE_NAME, SessionManager, require_operator
from sitewatch.logging_utils import redact_url

_log = logging.getLogger(__name__)
VIDEO_MAX_STREAMS = 8
VIDEO_READ_TIMEOUT_S = 15.0
VIDEO_CONNECT_TIMEOUT_S = 3.0
VIDEO_MAX_DURATION_S = 600.0  # then the browser reconnects: re-authenticated and re-audited
VIDEO_SESSION_CHECK_S = 5.0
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
            if self._used <= 0:
                raise ValueError("video slot released twice")
            self._used -= 1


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


class VideoStream:
    """One relayed stream: owns the upstream response and exactly one slot. `close()` is
    idempotent, so every exit path (end, error, disconnect, cancel, never started) may call it."""

    def __init__(
        self,
        resp: httpx.Response,
        slots: VideoSlots,
        still_valid: Callable[[], bool],
        mono: Callable[[], float] = time.monotonic,
        max_duration_s: float = VIDEO_MAX_DURATION_S,
    ) -> None:
        self._resp = resp
        self._slots = slots
        self._still_valid = still_valid
        self._mono = mono
        self._max = max_duration_s
        self.closed = False

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self._resp.aclose()
        finally:
            self._slots.release()

    def still_valid(self) -> bool:
        return self._still_valid()

    async def chunks(self) -> AsyncGenerator[bytes]:
        """Upstream body chunk by chunk. Ends when the upstream ends or fails, the operator's
        session stops verifying (checked every 5 s), or the duration cap is reached."""
        started = checked = self._mono()
        try:
            async for chunk in self._resp.aiter_raw():
                now = self._mono()
                if now - started >= self._max:
                    break
                if now - checked >= VIDEO_SESSION_CHECK_S:
                    checked = now
                    if not self._still_valid():
                        break
                yield chunk
        except httpx.HTTPError as exc:
            _log.warning("video relay upstream failed mid-stream: %s", type(exc).__name__)
        finally:
            await self.close()


class VideoResponse(StreamingResponse):
    """Frees the stream on every path, and enforces the limits whatever the client does:
    a hard deadline, a session watchdog and a per-write timeout (a client that stops reading
    blocks `send()`, so no chunk-driven check could ever run)."""

    def __init__(
        self,
        stream: VideoStream,
        max_duration_s: float = VIDEO_MAX_DURATION_S,
        check_s: float = VIDEO_SESSION_CHECK_S,
        write_timeout_s: float = VIDEO_READ_TIMEOUT_S,
    ) -> None:
        super().__init__(
            stream.chunks(), media_type="video/mp4", headers={"Cache-Control": "no-store"}
        )
        self._stream = stream
        self._max = max_duration_s
        self._check = check_s
        self._write_timeout = write_timeout_s

    async def _watchdog(self, scope: anyio.CancelScope) -> None:
        while True:
            await anyio.sleep(self._check)
            if not self._stream.still_valid():
                scope.cancel()
                return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        stalled = False

        async def timed_send(message: MutableMapping[str, Any]) -> None:
            nonlocal stalled
            try:
                with anyio.fail_after(self._write_timeout):
                    await send(message)
            except TimeoutError:
                stalled = True
                _log.warning("video client stopped reading; dropping the stream")
                raise

        watchdog: asyncio.Task[None] | None = None
        try:
            with anyio.CancelScope(deadline=anyio.current_time() + self._max) as cs:
                watchdog = asyncio.create_task(self._watchdog(cs))
                await super().__call__(scope, receive, timed_send)
        except BaseException as exc:
            if not (stalled and _only_timeouts(exc)):
                raise
        finally:
            if watchdog is not None:
                watchdog.cancel()
            await self._stream.close()


def _only_timeouts(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):  # pyright: ignore[reportUnknownArgumentType]
        return all(_only_timeouts(e) for e in exc.exceptions)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportUnknownArgumentType]
    return isinstance(exc, TimeoutError | ClientDisconnect)


router = APIRouter(prefix="/api/v1/video", dependencies=[Depends(require_operator)])


@router.get("/config")
def video_config(request: Request) -> dict[str, bool]:
    return {"enabled": bool(request.app.state.settings.video_relay_url)}


@router.get("/{site_id}/{camera}.mp4")
async def video_stream(
    site_id: str, camera: str, request: Request, operator: Annotated[str, Depends(require_operator)]
) -> VideoResponse:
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
        req = client.build_request("GET", url, params={"src": camera, "video": "h264"})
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
    sessions: SessionManager = state.sessions
    token = request.cookies.get(COOKIE_NAME)

    def still_valid() -> bool:
        return sessions.verify(token) == operator

    return VideoResponse(VideoStream(resp, slots, still_valid))
