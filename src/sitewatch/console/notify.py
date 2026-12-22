"""Phone push notifications for ALERT incidents via a self-hosted ntfy server (Task 12b, R37/R40).

The push is a heads-up only: the guard still handles the incident in the console.

- Trigger: the ingest route claims the push (`Repository.claim_push`: one `pushes` row, state
  pending) for the upsert that first stored the incident as ALERT (new ALERT or a raise, R29),
  then calls `Notifier.alert()`. Repeats, guard actions and restarts never create another.
- Never blocks ingest or SSE: `alert()` / `snapshot_stored()` only schedule work on the loop.
- Snapshot: the push becomes ready when the snapshot is stored or SNAPSHOT_WAIT_S after the
  ALERT, whichever comes first. Waiting is a timer, not a worker. NTFY_ATTACH_SNAPSHOT=false
  sends text only (ntfy serves attachments as capability URLs, R40).
- Fairness: ready pushes sit in per-site queues (capped) drained round-robin by the workers, so
  a flood from one site cannot hold back another. A push that does not fit its site queue stays
  pending in the DB ("push deferred") and the sweeper brings it back.
- Delivery state is persisted: pending -> sending -> sent | failed, or back to pending with a
  next attempt time. One HTTP attempt per step; 5xx, 429 and network errors are retried by the
  sweeper up to 3 times (RETRY_DELAYS_S) within MAX_AGE of the ALERT; other 4xx are final.
  Every attempt is audited (actor system:notify). `begin_push_attempt` (pending -> sending) is
  atomic, so a push is never sent twice by this process.
- Restart: pushes still pending are resumed by the sweeper. A push left in "sending" (console
  stopped mid-request: ntfy may or may not have accepted it) is marked failed and audited, not
  resent: a duplicate alarm on the guard's phone is worse than one audited, visible miss.
- Secrets: the token/password only ever go into the Authorization header. Log lines carry the
  incident id, the redacted URL and an HTTP status or exception class name, nothing else.

Protocol reference (https://docs.ntfy.sh/publish/): PUT <base>/<topic> with Title, Priority,
Tags, Click headers; an attachment is sent as the request body with a Filename header, the text
then goes in the Message header. Non-ASCII header values use RFC 2047 encoded words.
"""

import asyncio
import base64
import logging
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from sitewatch.clock import Clock, SystemClock
from sitewatch.console.db import Repository, StoredIncident
from sitewatch.console.media import SNAPSHOT_MAX, is_jpeg
from sitewatch.console.settings import NotifySettings
from sitewatch.console.web import local_time
from sitewatch.logging_utils import redact_url

log = logging.getLogger(__name__)

ACTOR = "system:notify"
SNAPSHOT_WAIT_S = 15.0
WORKERS = 2
PER_SITE_QUEUE = 8  # ready pushes per site held in memory; more are deferred to the sweeper
TIMEOUT_S = 5.0
RETRY_DELAYS_S: tuple[float, ...] = (15.0, 60.0, 180.0)  # 3 retries, all within MAX_AGE
MAX_AGE = timedelta(minutes=10)  # no attempt later than this after the ALERT
SWEEP_INTERVAL_S = 5.0
DEFER_S = 10.0  # a push deferred for a full site queue is due again after this
FRESH_GRACE_S = 5.0  # sweeper leaves brand-new pushes to the live alert() path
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


class Notifier:
    def __init__(
        self,
        settings: NotifySettings,
        repo: Repository,
        clock: Clock | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        workers: int = WORKERS,
        per_site_queue: int = PER_SITE_QUEUE,
        snapshot_wait: float = SNAPSHOT_WAIT_S,
        retry_delays: tuple[float, ...] = RETRY_DELAYS_S,
        max_age: timedelta = MAX_AGE,
        sweep_interval: float = SWEEP_INTERVAL_S,
        timeout: float = TIMEOUT_S,
    ) -> None:
        settings.validate()
        self._settings = settings
        self._repo = repo
        self._clock = clock if clock is not None else SystemClock()
        self._transport = transport
        self._workers = workers
        self._per_site_queue = per_site_queue
        self._snapshot_wait = snapshot_wait if settings.attach_snapshot else 0.0
        self._retry_delays = retry_delays
        self._max_age = max_age
        self._sweep_interval = sweep_interval
        self._timeout = timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: httpx.AsyncClient | None = None
        self._tasks: list[asyncio.Task[None]] = []
        # Loop-thread state: waiting for a snapshot, ready per site, being sent.
        self._waiting: dict[str, asyncio.TimerHandle] = {}
        self._site_of: dict[str, str] = {}
        self._queues: dict[str, deque[str]] = {}
        self._rr: deque[str] = deque()  # sites with ready pushes, in round-robin order
        self._ready = asyncio.Semaphore(0)
        self._inflight: set[str] = set()

    @property
    def enabled(self) -> bool:
        return self._settings.enabled

    # --- lifecycle (FastAPI lifespan) --------------------------------------------------
    async def start(self) -> None:
        if not self.enabled:
            return
        warning = self._settings.transport_warning()
        if warning:
            log.warning(warning)
        self._loop = asyncio.get_running_loop()
        self._ready = asyncio.Semaphore(0)
        self._client = httpx.AsyncClient(transport=self._transport, timeout=self._timeout)
        await asyncio.to_thread(self._recover)
        self._tasks = [asyncio.create_task(self._worker()) for _ in range(self._workers)]
        self._tasks.append(asyncio.create_task(self._sweeper()))
        await self.sweep()  # resume what is pending from before this start
        log.info(
            "phone push on: publishing to %s (snapshots %s)",
            redact_url(self._settings.url),
            "attached" if self._settings.attach_snapshot else "off",
        )

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        for handle in self._waiting.values():
            handle.cancel()
        self._waiting.clear()
        self._queues.clear()
        self._rr.clear()
        self._site_of.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._loop = None

    async def idle(self, timeout: float = 5.0) -> None:
        """Wait until nothing is waiting, queued or being sent (tests)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        await asyncio.sleep(0)  # let callbacks scheduled by alert() run first
        while self._waiting or self._rr or self._inflight:
            if loop.time() > deadline:
                raise TimeoutError("notifier did not become idle")
            await asyncio.sleep(0.01)

    # --- producers (thread-safe; never block) -------------------------------------------
    def alert(self, incident_id: str, site_id: str) -> None:
        """The push row is already claimed (pending). If the notifier is not running, the
        sweeper resumes it at the next start."""
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._admit, incident_id, site_id, True)

    def snapshot_stored(self, incident_id: str) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._snapshot_arrived, incident_id)

    # --- event loop side ----------------------------------------------------------------
    def _tracked(self, incident_id: str) -> bool:
        return incident_id in self._site_of or incident_id in self._inflight

    def _admit(self, incident_id: str, site_id: str, wait_for_snapshot: bool) -> None:
        if self._tracked(incident_id) or self._loop is None:
            return
        self._site_of[incident_id] = site_id
        if (
            wait_for_snapshot
            and self._snapshot_wait > 0
            and self._repo.get_media(incident_id, "snapshot") is None
        ):
            self._waiting[incident_id] = self._loop.call_later(
                self._snapshot_wait, self._make_ready, incident_id
            )
        else:
            self._make_ready(incident_id)

    def _snapshot_arrived(self, incident_id: str) -> None:
        handle = self._waiting.get(incident_id)
        if handle is not None:
            handle.cancel()
            self._make_ready(incident_id)

    def _make_ready(self, incident_id: str) -> None:
        self._waiting.pop(incident_id, None)
        site = self._site_of[incident_id]
        queue = self._queues.setdefault(site, deque())
        if len(queue) >= self._per_site_queue:
            self._site_of.pop(incident_id, None)
            retry_at = self._clock.now() + timedelta(seconds=DEFER_S)
            self._repo.defer_push(incident_id, retry_at, "site queue full")
            log.warning("push for incident %s deferred: site %s queue full", incident_id, site)
            self._audit("push deferred", incident_id, "site queue full")
            if not queue:
                self._queues.pop(site, None)
            return
        queue.append(incident_id)
        if site not in self._rr:
            self._rr.append(site)
        self._ready.release()

    def _next(self) -> str:
        site = self._rr.popleft()
        queue = self._queues[site]
        incident_id = queue.popleft()
        if queue:
            self._rr.append(site)
        else:
            del self._queues[site]
        return incident_id

    async def _worker(self) -> None:
        while True:
            await self._ready.acquire()
            incident_id = self._next()
            self._inflight.add(incident_id)
            try:
                await self._attempt(incident_id)
            except Exception as exc:  # noqa: BLE001 - a bad push must not kill the worker
                log.error("push for incident %s failed: %s", incident_id, type(exc).__name__)
            finally:
                self._inflight.discard(incident_id)
                self._site_of.pop(incident_id, None)

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(self._sweep_interval)
            try:
                await self.sweep()
            except Exception as exc:  # noqa: BLE001 - keep sweeping
                log.error("push sweep failed: %s", type(exc).__name__)

    async def sweep(self) -> None:
        """Bring back due pending pushes (retries, deferred, resumed after a restart) and fail
        the ones older than MAX_AGE."""
        now = self._clock.now()
        rows = await asyncio.to_thread(self._repo.due_pushes, now)
        fresh = now - timedelta(seconds=self._snapshot_wait + FRESH_GRACE_S)
        for row in rows:
            incident_id: str = row["incident_id"]
            if self._tracked(incident_id):
                continue
            if row["attempts"] == 0 and row["created_at"] > fresh:
                continue  # just claimed: the live alert() path owns it
            if now - row["created_at"] > self._max_age:
                await asyncio.to_thread(self._repo.finish_push, incident_id, "failed", "expired")
                log.warning("push for incident %s expired unsent", incident_id)
                self._audit(
                    "push failed",
                    incident_id,
                    "expired",
                    attempt=row["attempts"],
                    final=True,
                )
                continue
            self._admit(incident_id, row["site_id"], False)

    def _recover(self) -> None:
        """At start: a push left in 'sending' has an unknown outcome; mark it failed (audited)
        instead of risking a duplicate. Pending pushes are resumed by the sweeper."""
        for row in self._repo.pushes_in_state("sending"):
            status = "outcome unknown: console stopped during send"
            self._repo.finish_push(row["incident_id"], "failed", status)
            log.warning("push for incident %s: %s; not resent", row["incident_id"], status)
            self._audit(
                "push failed", row["incident_id"], status, attempt=row["attempts"], final=True
            )

    async def _attempt(self, incident_id: str) -> None:
        attempt = await asyncio.to_thread(self._repo.begin_push_attempt, incident_id)
        if attempt is None:
            return  # already sent, failed, or being sent: never twice
        push = await asyncio.to_thread(self._repo.get_push, incident_id)
        inc = await asyncio.to_thread(self._repo.get_incident, incident_id)
        if inc is None or push is None:
            await asyncio.to_thread(
                self._repo.finish_push, incident_id, "failed", "incident not found"
            )
            self._audit("push failed", incident_id, "incident not found", final=True)
            return
        snapshot = None
        if self._settings.attach_snapshot:
            snapshot = await asyncio.to_thread(self._read_snapshot, incident_id)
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
        status, retryable = await self._send(msg)
        if isinstance(status, int) and 200 <= status < 300:
            await asyncio.to_thread(self._repo.finish_push, incident_id, "sent", str(status))
            log.info(
                "push sent for incident %s (HTTP %s, attempt %d, snapshot %s)",
                incident_id,
                status,
                attempt,
                "attached" if snapshot is not None else "not attached",
            )
            self._audit(
                "push sent", incident_id, status, attempt=attempt, snapshot=snapshot is not None
            )
            return
        detail = f"HTTP {status}" if isinstance(status, int) else status
        where = redact_url(self._settings.url)
        now = self._clock.now()
        if retryable and attempt <= len(self._retry_delays):
            delay = self._retry_delays[attempt - 1]
            retry_at = now + timedelta(seconds=delay)
            if retry_at - push["created_at"] <= self._max_age:
                await asyncio.to_thread(
                    self._repo.finish_push, incident_id, "pending", detail, retry_at
                )
                log.warning(
                    "push for incident %s to %s failed: %s (attempt %d); retry in %.0f s",
                    incident_id,
                    where,
                    detail,
                    attempt,
                    delay,
                )
                self._audit(
                    "push failed",
                    incident_id,
                    status,
                    attempt=attempt,
                    final=False,
                    retry_in_s=delay,
                )
                return
        await asyncio.to_thread(self._repo.finish_push, incident_id, "failed", detail)
        why = "not retried" if not retryable else "giving up"
        log.warning(
            "push for incident %s to %s failed: %s (attempt %d); %s",
            incident_id,
            where,
            detail,
            attempt,
            why,
        )
        self._audit("push failed", incident_id, status, attempt=attempt, final=True)

    async def _send(self, msg: PushMessage) -> tuple[int | str, bool]:
        """One HTTP attempt: (HTTP status or 'network error', retryable)."""
        assert self._client is not None
        url, headers, content = build_request(self._settings, msg)
        try:
            resp = await self._client.put(url, headers=headers, content=content)
        except httpx.HTTPError as exc:
            log.debug("push request error: %s", type(exc).__name__)
            return "network error", True
        code = resp.status_code
        return code, code == 429 or code >= 500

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

    def _audit(self, action: str, incident_id: str, status: int | str, **extra: Any) -> None:
        try:
            self._repo.add_audit(ACTOR, action, incident_id, {"status": status, **extra})
        except Exception as exc:  # noqa: BLE001 - auditing must not break the push path
            log.error(
                "audit of %s for incident %s failed: %s", action, incident_id, type(exc).__name__
            )
