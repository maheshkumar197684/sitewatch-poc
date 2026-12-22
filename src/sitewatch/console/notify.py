"""Phone push notifications for ALERT incidents via a self-hosted ntfy server (Task 12b, R37).

The push is a heads-up only: the guard still handles the incident in the console.

- Trigger: the ingest route calls `Notifier.alert()` once per incident, for the upsert that
  first stored it as ALERT (new ALERT or a raise to ALERT, R29); `Repository.claim_push`
  persists that in `notified_at`, so repeats, guard actions and restarts never push again.
- Never blocks ingest or SSE: `alert()` only schedules an enqueue on the event loop. Background
  workers drain a bounded queue; a full queue drops the push (logged and audited).
- The snapshot JPEG is attached when it is stored within SNAPSHOT_WAIT_S of the ALERT;
  otherwise the one message goes out without it.
- Retries up to 3 times with backoff on 5xx, 429 and network errors; other 4xx are not retried.
- Secrets: the token/password only ever go into the Authorization header. Log lines carry the
  incident id, the redacted URL and an HTTP status or exception class name, nothing else.

Protocol reference (https://docs.ntfy.sh/publish/): PUT <base>/<topic> with Title, Priority,
Tags, Click headers; an attachment is sent as the request body with a Filename header, the text
then goes in the Message header. Non-ASCII header values use RFC 2047 encoded words.
"""

import asyncio
import base64
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from sitewatch.console.db import Repository, StoredIncident
from sitewatch.console.media import SNAPSHOT_MAX, is_jpeg
from sitewatch.console.settings import NotifySettings
from sitewatch.console.web import local_time
from sitewatch.logging_utils import redact_url

log = logging.getLogger(__name__)

ACTOR = "system:notify"
SNAPSHOT_WAIT_S = 15.0
QUEUE_SIZE = 32
WORKERS = 2
TIMEOUT_S = 5.0
BACKOFF_S: tuple[float, ...] = (1.0, 3.0, 9.0)  # one sleep per retry: 3 retries
MAX_REASONS = 3


@dataclass(frozen=True)
class PushMessage:
    title: str
    body: str
    priority: str = "high"
    tags: tuple[str, ...] = ("rotating_light",)
    click: str | None = None
    attachment: bytes | None = None
    filename: str = "snapshot.jpg"


def encode_header(text: str) -> str:
    """Printable ASCII as is; anything else (·, accents, newlines) as an RFC 2047 word."""
    if all(" " <= ch <= "~" for ch in text):
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode("ascii") + "?="


def auth_header(settings: NotifySettings) -> str:
    if settings.token:
        return f"Bearer {settings.token}"
    raw = f"{settings.user}:{settings.password}".encode()
    return "Basic " + base64.b64encode(raw).decode("ascii")


def build_request(
    settings: NotifySettings, msg: PushMessage, base_url: str | None = None
) -> tuple[str, dict[str, str], bytes]:
    """(url, headers, body) of the ntfy publish request."""
    base = (base_url or settings.url).rstrip("/")
    headers = {
        "Title": encode_header(msg.title),
        "Priority": msg.priority,
        "Tags": ",".join(msg.tags),
        "Authorization": auth_header(settings),
    }
    if msg.click:
        headers["Click"] = msg.click
    if msg.attachment is not None:
        headers["Filename"] = msg.filename
        headers["Message"] = encode_header(msg.body)
        content = msg.attachment
    else:
        content = msg.body.encode()
    return f"{base}/{settings.topic}", headers, content


def alert_message(
    inc: StoredIncident,
    site_name: str,
    timezone: str | None,
    public_url: str,
    attachment: bytes | None = None,
) -> PushMessage:
    hhmm, zone = local_time(inc.condition_met_at or inc.started_at, timezone)
    when = f"{hhmm} {zone} site time"
    if inc.demo_time:
        when += " · DEMO TIME"
    lines = [f"Rule: {', '.join(inc.rule_ids) or '-'}"]
    if inc.reasons:
        lines.append("; ".join(inc.reasons[:MAX_REASONS]))
    lines.append(when)
    if inc.clock_skew:
        lines.append("Site clock was off: times approximate")
    return PushMessage(
        title=f"ALERT · {site_name} · {inc.camera}",
        body="\n".join(lines),
        click=f"{public_url}/#incident={inc.incident_id}" if public_url else None,
        attachment=attachment,
    )


def push_test_message() -> PushMessage:
    return PushMessage(
        title="SiteWatch test",
        body="Test notification from SiteWatch. If you can read this, phone push works.",
        priority="default",
        tags=("white_check_mark",),
    )


def send_test_push(
    settings: NotifySettings, base_url: str, transport: httpx.BaseTransport | None = None
) -> int:
    """Publish the test message once (no retries). Returns the HTTP status."""
    url, headers, content = build_request(settings, push_test_message(), base_url)
    with httpx.Client(transport=transport, timeout=TIMEOUT_S) as client:
        return client.put(url, headers=headers, content=content).status_code


@dataclass(frozen=True)
class _Job:
    incident_id: str
    deadline: float  # loop.time() after which the snapshot is no longer waited for


class Notifier:
    def __init__(
        self,
        settings: NotifySettings,
        repo: Repository,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        queue_size: int = QUEUE_SIZE,
        workers: int = WORKERS,
        snapshot_wait: float = SNAPSHOT_WAIT_S,
        backoff: tuple[float, ...] = BACKOFF_S,
        timeout: float = TIMEOUT_S,
    ) -> None:
        settings.validate()
        self._settings = settings
        self._repo = repo
        self._transport = transport
        self._queue_size = queue_size
        self._workers = workers
        self._snapshot_wait = snapshot_wait
        self._backoff = backoff
        self._timeout = timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[_Job] | None = None
        self._client: httpx.AsyncClient | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._snapshot_events: dict[str, asyncio.Event] = {}

    @property
    def enabled(self) -> bool:
        return self._settings.enabled

    # --- lifecycle (FastAPI lifespan) --------------------------------------------------
    async def start(self) -> None:
        if not self.enabled:
            return
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=self._queue_size)
        self._client = httpx.AsyncClient(transport=self._transport, timeout=self._timeout)
        self._tasks = [asyncio.create_task(self._worker()) for _ in range(self._workers)]
        log.info("phone push on: publishing to %s", redact_url(self._settings.url))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._loop = None

    async def drain(self, timeout: float) -> None:
        """Wait until every queued push is handled (tests)."""
        await asyncio.sleep(0)  # let enqueue callbacks scheduled by alert() run first
        if self._queue is not None:
            await asyncio.wait_for(self._queue.join(), timeout)

    # --- producers (thread-safe; never block) -------------------------------------------
    def alert(self, incident_id: str) -> None:
        loop = self._loop
        if loop is None:
            log.warning("push for incident %s dropped: notifier not running", incident_id)
            self._audit("push failed", incident_id, "notifier not running")
            return
        loop.call_soon_threadsafe(self._enqueue, incident_id)

    def snapshot_stored(self, incident_id: str) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._mark_snapshot, incident_id)

    # --- event loop side ----------------------------------------------------------------
    def _enqueue(self, incident_id: str) -> None:
        assert self._queue is not None and self._loop is not None
        job = _Job(incident_id, self._loop.time() + self._snapshot_wait)
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            log.warning("push for incident %s dropped: queue full", incident_id)
            self._audit("push failed", incident_id, "queue full")
            return
        self._snapshot_events.setdefault(incident_id, asyncio.Event())

    def _mark_snapshot(self, incident_id: str) -> None:
        event = self._snapshot_events.get(incident_id)
        if event is not None:
            event.set()

    async def _worker(self) -> None:
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            try:
                await self._handle(job)
            except Exception as exc:  # noqa: BLE001 - a bad job must not kill the worker
                log.error("push for incident %s failed: %s", job.incident_id, type(exc).__name__)
                self._audit("push failed", job.incident_id, "error")
            finally:
                self._snapshot_events.pop(job.incident_id, None)
                self._queue.task_done()

    async def _handle(self, job: _Job) -> None:
        snapshot = await self._wait_for_snapshot(job)
        inc = await asyncio.to_thread(self._repo.get_incident, job.incident_id)
        if inc is None:
            log.warning("push for incident %s skipped: incident not found", job.incident_id)
            return
        sites = await asyncio.to_thread(self._repo.list_sites)
        empty: dict[str, Any] = {}
        site = next((s for s in sites if s["site_id"] == inc.site_id), empty)
        msg = alert_message(
            inc,
            str(site.get("name") or inc.site_id),
            site.get("timezone"),
            self._settings.public_url,
            snapshot,
        )
        ok, status = await self._publish(job.incident_id, msg)
        if ok:
            log.info(
                "push sent for incident %s (HTTP %s, snapshot %s)",
                job.incident_id,
                status,
                "attached" if snapshot is not None else "not yet stored",
            )
            self._audit("push sent", job.incident_id, status, snapshot=snapshot is not None)
        else:
            self._audit("push failed", job.incident_id, status)

    async def _wait_for_snapshot(self, job: _Job) -> bytes | None:
        data = await asyncio.to_thread(self._read_snapshot, job.incident_id)
        event = self._snapshot_events.get(job.incident_id)
        assert self._loop is not None
        remaining = job.deadline - self._loop.time()
        if data is None and event is not None and remaining > 0:
            try:
                await asyncio.wait_for(event.wait(), remaining)
            except TimeoutError:
                return None
            data = await asyncio.to_thread(self._read_snapshot, job.incident_id)
        return data

    def _read_snapshot(self, incident_id: str) -> bytes | None:
        media = self._repo.get_media(incident_id, "snapshot")
        if media is None:
            return None
        try:
            data = Path(media.path).read_bytes()
        except OSError as exc:
            log.warning("snapshot for incident %s unreadable: %s", incident_id, type(exc).__name__)
            return None
        return data if is_jpeg(data) and len(data) <= SNAPSHOT_MAX else None

    async def _publish(self, incident_id: str, msg: PushMessage) -> tuple[bool, int | str]:
        assert self._client is not None
        url, headers, content = build_request(self._settings, msg)
        where = redact_url(url)
        attempts = 1 + len(self._backoff)
        status: int | str = "network error"
        detail = ""
        for attempt in range(attempts):
            try:
                resp = await self._client.put(url, headers=headers, content=content)
            except httpx.HTTPError as exc:
                status = "network error"
                detail = type(exc).__name__
            else:
                if resp.is_success:
                    return True, resp.status_code
                status = resp.status_code
                detail = f"HTTP {status}"
                if status != 429 and status < 500:
                    log.warning(
                        "push for incident %s to %s rejected: %s (not retried)",
                        incident_id,
                        where,
                        detail,
                    )
                    return False, status
            if attempt + 1 < attempts:
                delay = self._backoff[attempt]
                log.warning(
                    "push for incident %s to %s failed: %s; retry %d in %.0f s",
                    incident_id,
                    where,
                    detail,
                    attempt + 1,
                    delay,
                )
                await asyncio.sleep(delay)
            else:
                log.warning(
                    "push for incident %s to %s failed: %s; giving up after %d attempts",
                    incident_id,
                    where,
                    detail,
                    attempts,
                )
        return False, status

    def _audit(self, action: str, incident_id: str, status: int | str, **extra: Any) -> None:
        try:
            self._repo.add_audit(ACTOR, action, incident_id, {"status": status, **extra})
        except Exception as exc:  # noqa: BLE001 - auditing must not break the push path
            log.error("audit of %s for incident %s failed: %s", action, incident_id, exc)
