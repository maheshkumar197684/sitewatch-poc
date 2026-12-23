"""Phone push notifications for ALERT incidents via a self-hosted ntfy server (Task 12b,
R37/R40/R41).

The push is a heads-up only: the guard still handles the incident in the console.

- Trigger: the ingest upsert that first stores an incident as ALERT (new ALERT or a raise, R29)
  also creates its `pushes` row (state pending) in the SAME transaction
  (`Repository.upsert_incident_push`), then calls `Notifier.alert()`. Repeats, guard actions
  and restarts never create another.
- Never blocks ingest or SSE: `alert()` / `snapshot_stored()` only schedule work on the loop;
  every DB read/write of the notifier runs in a thread (asyncio.to_thread).
- Snapshot: the push becomes ready when the snapshot is stored or SNAPSHOT_WAIT_S after the
  ALERT, whichever comes first. Waiting is a timer, not a worker. NTFY_ATTACH_SNAPSHOT=false
  sends text only (ntfy serves attachments as capability URLs, R40). At most
  ATTACH_BUDGET_PER_HOUR attachments per site per hour (then text-only, audited once an hour).
  A push whose attachment ntfy rejects is resent at once text-only.
- Fairness: ready pushes sit in per-site queues (capped) drained round-robin by the workers, so
  a flood from one site cannot hold back another. A push that does not fit stays pending in the
  DB ("push deferred", audited once per push); the sweeper selects due pushes per site
  (ROW_NUMBER per site) and only into free queue slots, leaving the rest untouched.
- Delivery state is persisted: pending -> sending -> sent | failed, or back to pending with a
  next attempt time. Connect-phase errors, 5xx and 429 are retried by the sweeper (3 HTTP
  attempts in all, RETRY_DELAYS_S) within MAX_AGE of the ALERT. Read-phase errors (the request
  may have reached ntfy) and other 4xx are final. Every attempt is audited (actor
  system:notify). `begin_push_attempt` (pending -> sending) is atomic: never sent twice.
- A push never stays in 'sending': an unexpected error fails it (audited); the sweeper fails
  abandoned 'sending' rows; a graceful stop lets in-flight sends finish for STOP_DRAIN_S, then
  fails the rest (audited); at start, leftovers from a crash are failed (audited), not resent:
  a duplicate alarm on the guard's phone is worse than one audited, visible miss.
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
from collections.abc import Coroutine
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx

from sitewatch.clock import Clock, SystemClock
from sitewatch.console.db import Repository, StoredIncident
from sitewatch.console.media import SNAPSHOT_MAX, is_jpeg
from sitewatch.console.settings import NotifySettings
from sitewatch.console.timefmt import us_time_parts
from sitewatch.logging_utils import redact_url

log = logging.getLogger(__name__)

ACTOR = "system:notify"
SNAPSHOT_WAIT_S = 15.0
WORKERS = 2
PER_SITE_QUEUE = 8  # ready pushes per site held in memory; more are deferred to the sweeper
TIMEOUT_S = 5.0
RETRY_DELAYS_S: tuple[float, ...] = (15.0, 60.0)  # 2 retries: 3 HTTP attempts in all (R40/R41)
MAX_AGE = timedelta(minutes=10)  # no attempt later than this after the ALERT
SWEEP_INTERVAL_S = 5.0
DEFER_S = 10.0  # a push deferred for a full site queue is due again after this
FRESH_GRACE_S = 5.0  # sweeper leaves brand-new pushes to the live alert() path
STOP_DRAIN_S = 5.0  # graceful stop waits this long for in-flight sends
STALE_SENDING_GRACE_S = 30.0  # 'sending' older than timeout + this, not in flight: abandoned
ATTACH_BUDGET_PER_HOUR = 30  # snapshot attachments per site per hour; beyond: text-only
_HOUR = timedelta(hours=1)
# ntfy error codes (server/errors.go, v2.38.4) that reject the attachment, not the message:
# attachment URL invalid / attachments disallowed / expiry before delivery / too large or
# bandwidth limit / daily bandwidth reached. 413 is treated the same whatever its code.
ATTACHMENT_REJECT_CODES = frozenset({40013, 40014, 40015, 41301, 42905})
# Errors raised before the request reached ntfy: safe to retry. Anything later (read timeout,
# dropped connection) has an unknown outcome and is final, like a restart mid-send.
_CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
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
        headers["Click"] = encode_header(msg.click)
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
    hhmm, zone = us_time_parts(inc.condition_met_at or inc.started_at, timezone)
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
        title=f"Wardline · ALERT · {site_name} · {inc.camera}",
        body="\n".join(lines),
        click=f"{public_url}/#incident={inc.incident_id}" if public_url else None,
        attachment=attachment,
    )


def push_test_message() -> PushMessage:
    return PushMessage(
        title="Wardline test",
        body="Test notification from Wardline. If you can read this, phone push works.",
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
        attach_budget: int = ATTACH_BUDGET_PER_HOUR,
        stop_drain: float = STOP_DRAIN_S,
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
        self._attach_budget = attach_budget
        self._stop_drain = stop_drain
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: httpx.AsyncClient | None = None
        self._worker_tasks: list[asyncio.Task[None]] = []
        self._sweeper_task: asyncio.Task[None] | None = None
        self._spawned: set[asyncio.Task[None]] = set()
        self._stopping = False
        # Loop-thread state: waiting for a snapshot, ready per site, being sent.
        self._waiting: dict[str, asyncio.TimerHandle] = {}
        self._snapshot_seen: set[str] = set()
        self._site_of: dict[str, str] = {}
        self._queues: dict[str, deque[str]] = {}
        self._rr: deque[str] = deque()  # sites with ready pushes, in round-robin order
        self._ready = asyncio.Semaphore(0)
        self._inflight: set[str] = set()
        # Per-site snapshot attachment budget (R41): send times in the last hour.
        self._attached: dict[str, deque[datetime]] = {}
        self._budget_audited: dict[str, datetime] = {}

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
        self._stopping = False
        self._ready = asyncio.Semaphore(0)
        self._client = httpx.AsyncClient(transport=self._transport, timeout=self._timeout)
        await asyncio.to_thread(self._recover)
        self._worker_tasks = [asyncio.create_task(self._worker()) for _ in range(self._workers)]
        self._sweeper_task = asyncio.create_task(self._sweeper())
        await self.sweep()  # resume what is pending from before this start
        log.info(
            "phone push on: publishing to %s (snapshots %s)",
            redact_url(self._settings.url),
            "attached" if self._settings.attach_snapshot else "off",
        )

    async def stop(self) -> None:
        """Stop taking work, let in-flight sends finish (up to stop_drain s), then cancel.
        Queued and waiting pushes stay pending in the DB and resume at the next start."""
        self._stopping = True
        if self._sweeper_task is not None:
            self._sweeper_task.cancel()
        for handle in self._waiting.values():
            handle.cancel()
        self._waiting.clear()
        self._queues.clear()
        self._rr.clear()
        for iid in [i for i in self._site_of if i not in self._inflight]:
            del self._site_of[iid]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._stop_drain
        while self._inflight and loop.time() < deadline:
            await asyncio.sleep(0.02)
        tasks = [*self._worker_tasks, *self._spawned]
        if self._sweeper_task is not None:
            tasks.append(self._sweeper_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._worker_tasks, self._sweeper_task = [], None
        self._spawned.clear()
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
        while self._waiting or self._rr or self._inflight or self._spawned:
            if loop.time() > deadline:
                raise TimeoutError("notifier did not become idle")
            await asyncio.sleep(0.01)

    # --- producers (thread-safe; never block) -------------------------------------------
    def alert(self, incident_id: str, site_id: str) -> None:
        """The push row is already claimed (pending). If the notifier is not running, the
        sweeper resumes it at the next start."""
        loop = self._loop
        if loop is not None:
            # The coroutine is created on the loop, so nothing is left un-awaited if it stops.
            loop.call_soon_threadsafe(self._spawn_admit, incident_id, site_id)

    def snapshot_stored(self, incident_id: str) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._snapshot_arrived, incident_id)

    # --- event loop side ----------------------------------------------------------------
    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        if self._stopping:
            coro.close()
            return
        task = asyncio.get_running_loop().create_task(coro)
        self._spawned.add(task)
        task.add_done_callback(self._spawned.discard)

    def _spawn_admit(self, incident_id: str, site_id: str) -> None:
        if not self._stopping:
            self._spawn(self._admit(incident_id, site_id, True))

    def _tracked(self, incident_id: str) -> bool:
        return incident_id in self._site_of or incident_id in self._inflight

    async def _admit(self, incident_id: str, site_id: str, wait_for_snapshot: bool) -> None:
        if self._tracked(incident_id) or self._loop is None or self._stopping:
            return
        self._site_of[incident_id] = site_id  # tracked from here on, before any await
        if wait_for_snapshot and self._snapshot_wait > 0:
            media = await asyncio.to_thread(self._repo.get_media, incident_id, "snapshot")
            if self._stopping or incident_id not in self._site_of:
                return  # stopped (stop() sets _stopping before clearing _loop) or forgotten
            if media is None and incident_id not in self._snapshot_seen:
                self._waiting[incident_id] = self._loop.call_later(
                    self._snapshot_wait, self._spawn_ready, incident_id
                )
                return
        await self._make_ready(incident_id)

    def _spawn_ready(self, incident_id: str) -> None:
        self._spawn(self._make_ready(incident_id))

    def _snapshot_arrived(self, incident_id: str) -> None:
        handle = self._waiting.pop(incident_id, None)
        if handle is not None:
            handle.cancel()
            self._spawn_ready(incident_id)
        elif incident_id in self._site_of:
            self._snapshot_seen.add(incident_id)  # arrived while _admit was checking

    async def _make_ready(self, incident_id: str) -> None:
        self._waiting.pop(incident_id, None)
        self._snapshot_seen.discard(incident_id)
        site = self._site_of.get(incident_id)
        if site is None or self._stopping:
            return
        queue = self._queues.setdefault(site, deque())
        if len(queue) >= self._per_site_queue:
            del self._site_of[incident_id]
            if not queue:
                self._queues.pop(site, None)
            retry_at = self._clock.now() + timedelta(seconds=DEFER_S)
            first = await asyncio.to_thread(
                self._repo.defer_push, incident_id, retry_at, "site queue full"
            )
            if first:  # audit (and log) only a push's first deferral
                log.warning("push for incident %s deferred: site %s queue full", incident_id, site)
                await self._audit_async("push deferred", incident_id, "site queue full")
            return
        queue.append(incident_id)
        if site not in self._rr:
            self._rr.append(site)
        self._ready.release()

    def _next(self) -> str | None:
        if not self._rr:
            return None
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
            if incident_id is None or self._stopping:
                continue
            self._inflight.add(incident_id)
            try:
                await self._attempt(incident_id)
            except asyncio.CancelledError:
                # Stopped mid-send (after the drain): ntfy may or may not have it.
                self._fail_abnormal(incident_id, "outcome unknown: console stopped during send")
                raise
            except Exception as exc:  # noqa: BLE001 - a bad push must not kill the worker
                status = f"internal error: {type(exc).__name__}"
                log.error("push for incident %s failed: %s", incident_id, status)
                await asyncio.to_thread(self._fail_abnormal, incident_id, status)
            finally:
                self._inflight.discard(incident_id)
                self._site_of.pop(incident_id, None)

    def _fail_abnormal(self, incident_id: str, status: str) -> None:
        """A push leaving 'sending' abnormally is always failed and audited (R41)."""
        attempts = self._repo.fail_if_sending(incident_id, status)
        if attempts is not None:
            self._audit("push failed", incident_id, status, attempt=attempts, final=True)

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(self._sweep_interval)
            try:
                await self.sweep()
            except Exception as exc:  # noqa: BLE001 - keep sweeping
                log.error("push sweep failed: %s", type(exc).__name__)

    async def sweep(self) -> None:
        """Bring back due pending pushes (retries, deferred, resumed after a restart), fairly
        and only into free site-queue slots; fail pushes older than MAX_AGE and abandoned
        'sending' rows."""
        if self._loop is None or self._stopping:
            return
        now = self._clock.now()
        stale_before = now - timedelta(seconds=self._timeout + STALE_SENDING_GRACE_S)
        for row in await asyncio.to_thread(self._repo.pushes_in_state, "sending"):
            iid = row["incident_id"]
            if iid not in self._inflight and row["updated_at"] < stale_before:
                log.warning("push for incident %s abandoned in sending; failing it", iid)
                await asyncio.to_thread(
                    self._fail_abnormal, iid, "outcome unknown: attempt abandoned"
                )
        free: dict[str, int] = {}
        for iid, site in self._site_of.items():
            if iid not in self._inflight:
                free[site] = free.get(site, 0) + 1  # queued or waiting: uses a slot
        rows = await asyncio.to_thread(self._repo.due_pushes, now, 2 * self._per_site_queue)
        fresh = now - timedelta(seconds=self._snapshot_wait + FRESH_GRACE_S)
        for row in rows:
            incident_id: str = row["incident_id"]
            site: str = row["site_id"]
            if self._tracked(incident_id):
                continue
            if row["attempts"] == 0 and row["created_at"] > fresh:
                continue  # just claimed: the live alert() path owns it
            if now - row["created_at"] > self._max_age:
                await asyncio.to_thread(self._repo.finish_push, incident_id, "failed", "expired")
                log.warning("push for incident %s expired unsent", incident_id)
                await self._audit_async(
                    "push failed", incident_id, "expired", attempt=row["attempts"], final=True
                )
                continue
            if free.get(site, 0) >= self._per_site_queue:
                continue  # site queue full: leave the row untouched (no defer, no audit)
            free[site] = free.get(site, 0) + 1
            await self._admit(incident_id, site, False)

    def _recover(self) -> None:
        """At start: a push left in 'sending' has an unknown outcome; mark it failed (audited)
        instead of risking a duplicate. Pending pushes are resumed by the sweeper."""
        for row in self._repo.pushes_in_state("sending"):
            status = "outcome unknown: console stopped during send"
            log.warning("push for incident %s: %s; not resent", row["incident_id"], status)
            self._fail_abnormal(row["incident_id"], status)

    # --- snapshot attachment budget -------------------------------------------------------
    def _budget_left(self, site: str) -> bool:
        cutoff = self._clock.now() - _HOUR
        sent = self._attached.setdefault(site, deque())
        while sent and sent[0] <= cutoff:
            sent.popleft()
        return len(sent) < self._attach_budget

    def _budget_spend(self, site: str) -> None:
        self._attached.setdefault(site, deque()).append(self._clock.now())

    def _budget_exhausted_first_in_hour(self, site: str) -> bool:
        now = self._clock.now()
        last = self._budget_audited.get(site)
        if last is not None and now - last < _HOUR:
            return False
        self._budget_audited[site] = now
        return True

    # --- one attempt ------------------------------------------------------------------------
    async def _attempt(self, incident_id: str) -> None:
        attempt = await asyncio.to_thread(self._repo.begin_push_attempt, incident_id)
        if attempt is None:
            return  # already sent, failed, or being sent: never twice
        push = await asyncio.to_thread(self._repo.get_push, incident_id)
        inc = await asyncio.to_thread(self._repo.get_incident, incident_id)
        if inc is None or push is None:
            await asyncio.to_thread(self._fail_abnormal, incident_id, "incident not found")
            return
        snapshot = None
        if self._settings.attach_snapshot:
            if self._budget_left(inc.site_id):
                snapshot = await asyncio.to_thread(self._read_snapshot, incident_id)
                if snapshot is not None:
                    self._budget_spend(inc.site_id)
            elif self._budget_exhausted_first_in_hour(inc.site_id):
                log.warning(
                    "site %s used its %d snapshot attachments this hour; sending text-only",
                    inc.site_id,
                    self._attach_budget,
                )
                await self._audit_async(
                    "push snapshot skipped",
                    incident_id,
                    "site attachment budget",
                    site_id=inc.site_id,
                    per_hour=self._attach_budget,
                )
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
        status, kind = await self._send(msg)
        extra: dict[str, Any] = {}
        if kind == "attachment_rejected":
            # The message was not stored; resend the same push at once without the snapshot.
            log.warning(
                "push for incident %s: snapshot rejected (%s); resending text-only",
                incident_id,
                f"HTTP {status}",
            )
            extra["attachment_rejected"] = status
            msg, snapshot = replace(msg, attachment=None), None
            status, kind = await self._send(msg)
        detail = f"HTTP {status}" if isinstance(status, int) else status
        if kind == "ok":
            await asyncio.to_thread(self._repo.finish_push, incident_id, "sent", detail)
            log.info(
                "push sent for incident %s (HTTP %s, attempt %d, snapshot %s)",
                incident_id,
                status,
                attempt,
                "attached" if snapshot is not None else "not attached",
            )
            await self._audit_async(
                "push sent",
                incident_id,
                status,
                attempt=attempt,
                snapshot=snapshot is not None,
                **extra,
            )
            return
        where = redact_url(self._settings.url)
        if kind == "retry" and attempt <= len(self._retry_delays):
            delay = self._retry_delays[attempt - 1]
            retry_at = self._clock.now() + timedelta(seconds=delay)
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
                await self._audit_async(
                    "push failed",
                    incident_id,
                    status,
                    attempt=attempt,
                    final=False,
                    retry_in_s=delay,
                    **extra,
                )
                return
        await asyncio.to_thread(self._repo.finish_push, incident_id, "failed", detail)
        why = "giving up" if kind == "retry" else "not retried"
        log.warning(
            "push for incident %s to %s failed: %s (attempt %d); %s",
            incident_id,
            where,
            detail,
            attempt,
            why,
        )
        await self._audit_async(
            "push failed", incident_id, status, attempt=attempt, final=True, **extra
        )

    async def _send(self, msg: PushMessage) -> tuple[int | str, str]:
        """One HTTP attempt: (HTTP status or error text, kind), kind one of ok / retry /
        final / attachment_rejected."""
        assert self._client is not None
        url, headers, content = build_request(self._settings, msg)
        try:
            resp = await self._client.put(url, headers=headers, content=content)
        except _CONNECT_ERRORS as exc:
            return f"connect error: {type(exc).__name__}", "retry"
        except httpx.HTTPError as exc:
            # The request may have reached ntfy: never resend (no duplicates).
            return f"outcome unknown: {type(exc).__name__}", "final"
        code = resp.status_code
        if 200 <= code < 300:
            return code, "ok"
        if msg.attachment is not None and (
            code == 413 or _ntfy_error_code(resp) in ATTACHMENT_REJECT_CODES
        ):
            return code, "attachment_rejected"
        if code == 429 or code >= 500:
            return code, "retry"
        return code, "final"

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

    async def _audit_async(
        self, action: str, incident_id: str, status: int | str, **extra: Any
    ) -> None:
        await asyncio.to_thread(self._audit, action, incident_id, status, **extra)

    def _audit(self, action: str, incident_id: str, status: int | str, **extra: Any) -> None:
        try:
            self._repo.add_audit(ACTOR, action, incident_id, {"status": status, **extra})
        except Exception as exc:  # noqa: BLE001 - auditing must not break the push path
            log.error(
                "audit of %s for incident %s failed: %s", action, incident_id, type(exc).__name__
            )


def _ntfy_error_code(resp: httpx.Response) -> int | None:
    """ntfy answers errors as JSON {"code": 41301, "http": 413, "error": "..."}."""
    try:
        data: Any = resp.json()
    except ValueError:
        return None
    if isinstance(data, dict):
        code = cast("dict[str, Any]", data).get("code")
        if isinstance(code, int):
            return code
    return None
