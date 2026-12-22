"""Media worker: fetches snapshots and clips from Frigate off the agent's lock.

The SiteAgent only *decides* jobs (under its lock) and hands them over through a bounded
queue without blocking. The worker fetches with no agent lock held and writes results
straight into the (thread-safe) Outbox, so a slow or hung Frigate never delays MQTT
handling, incident emission or heartbeats.

Retries: each job gets at most MAX_MEDIA_ATTEMPTS fetches, spaced RETRY_DELAY apart, then
it is given up with a warning. Ordering: a clip is only fetched once its incident's
snapshot job is resolved (sent or given up), so the snapshot always reaches central first.
`process_pending` must be called from one thread at a time (it takes its own lock).
"""

import logging
import queue
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, Protocol

from sitewatch.clock import Clock
from sitewatch.site_agent.outbox import Outbox

log = logging.getLogger(__name__)

MAX_MEDIA_ATTEMPTS: Final = 3
RETRY_DELAY: Final = timedelta(seconds=2)
DEFAULT_QUEUE_SIZE: Final = 256
_IDLE_WAIT_S: Final = 0.25


class MediaSource(Protocol):
    """What the agent needs from Frigate's HTTP API (FrigateMedia satisfies it)."""

    def snapshot(self, event_id: str) -> bytes | None: ...

    def clip(self, camera: str, start: datetime, end: datetime) -> bytes | None: ...


@dataclass
class MediaJob:
    kind: Literal["snapshot", "clip"]
    site_id: str
    incident_id: str
    event_id: str = ""  # snapshot jobs
    camera: str = ""  # clip jobs
    start: datetime | None = None  # clip window, already in Frigate (real) time
    end: datetime | None = None
    attempts: int = 0
    not_before: datetime | None = None


class MediaWorker:
    def __init__(
        self, source: MediaSource, outbox: Outbox, queue_size: int = DEFAULT_QUEUE_SIZE
    ) -> None:
        self._source = source
        self._outbox = outbox
        self._queue: queue.Queue[MediaJob] = queue.Queue(maxsize=queue_size)
        self._lock = threading.Lock()
        # Owned by the worker (guarded by _lock): jobs taken off the queue, and incidents
        # whose snapshot job is not resolved yet (their clips wait).
        self._pending: list[MediaJob] = []
        self._snapshot_unresolved: set[str] = set()

    def submit(self, job: MediaJob) -> None:
        """Hand a job to the worker without blocking; drop it (with a warning) if full."""
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            log.warning(
                "media queue full; dropping %s job for incident %s", job.kind, job.incident_id
            )

    def process_pending(self, now_real: datetime) -> int:
        """Run every due job once; return how many fetches were attempted. Never raises."""
        with self._lock:
            self._drain_queue()
            attempted = 0
            for job in list(self._pending):
                if job.not_before is not None and now_real < job.not_before:
                    continue
                if job.kind == "clip" and job.incident_id in self._snapshot_unresolved:
                    continue
                attempted += 1
                try:
                    done = self._run(job)
                except Exception:
                    log.exception("media job failed: %s for incident %s", job.kind, job.incident_id)
                    done = False
                if not done:
                    job.attempts += 1
                    if job.attempts < MAX_MEDIA_ATTEMPTS:
                        job.not_before = now_real + RETRY_DELAY
                        continue
                    log.warning(
                        "giving up on %s for incident %s after %d tries",
                        job.kind,
                        job.incident_id,
                        MAX_MEDIA_ATTEMPTS,
                    )
                self._pending.remove(job)
                if job.kind == "snapshot":
                    self._snapshot_unresolved.discard(job.incident_id)
            return attempted

    def run(self, stop: threading.Event, clock: Clock) -> None:
        """Worker loop for a daemon thread: process due jobs until `stop` is set."""
        while not stop.is_set():
            try:
                attempted = self.process_pending(clock.now())
            except Exception:  # process_pending never raises; belt and braces
                log.exception("media worker iteration failed")
                attempted = 0
            if attempted == 0:
                stop.wait(_IDLE_WAIT_S)

    def _drain_queue(self) -> None:
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                return
            if job.kind == "snapshot":
                self._snapshot_unresolved.add(job.incident_id)
            self._pending.append(job)

    def _run(self, job: MediaJob) -> bool:
        """Fetch and outbox one job; True when it succeeded."""
        if job.kind == "snapshot":
            data = self._source.snapshot(job.event_id)
            content_type = "image/jpeg"
        else:
            if job.start is None or job.end is None:
                return False
            data = self._source.clip(job.camera, job.start, job.end)
            content_type = "video/mp4"
        if data is None:
            return False
        self._outbox.enqueue(job.kind, job.incident_id, data, content_type, site_id=job.site_id)
        return True
