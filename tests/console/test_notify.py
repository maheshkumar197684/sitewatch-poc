"""Phone push for ALERTs via ntfy (Task 12b, R37/R40). ntfy is faked with httpx.MockTransport."""

import asyncio
import base64
import email.header
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.db import Repository, UpsertResult
from sitewatch.console.media import store_media
from sitewatch.console.notify import (
    Notifier,
    PushMessage,
    alert_message,
    build_request,
    push_test_message,
    send_test_push,
)
from sitewatch.console.settings import ConsoleSettings, NotifySettings, url_class
from sitewatch.contracts import IncidentUpsert, Verdict
from tests.conftest import FakeClock, valid_incident_kwargs

SITE = "construction-b"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
TOKEN = "tk_secrettoken0123456789abcdefg"
PASSWORD = "pub-password-very-secret"
TOPIC = "sitewatch-0123456789abcdef"
NTFY = NotifySettings(
    url="http://ntfy:80",
    topic=TOPIC,
    user="sitewatch-pub",
    password=PASSWORD,
    public_url="http://127.0.0.1:8080",
)


class FakeNtfy:
    """Records requests; answers with the scripted statuses (then 200), or raises."""

    def __init__(self, statuses: list[int | Exception | httpx.Response] | None = None) -> None:
        self.statuses = list(statuses or [])
        self.requests: list[httpx.Request] = []
        self.bodies: list[bytes] = []
        self.changed = threading.Condition()

    def handler(self, request: httpx.Request) -> httpx.Response:
        with self.changed:
            self.requests.append(request)
            self.bodies.append(request.read())
            self.changed.notify_all()
        outcome = self.statuses.pop(0) if self.statuses else 200
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, httpx.Response):
            return outcome
        return httpx.Response(outcome, json={"id": "x"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def wait_for(self, n: int, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        with self.changed:
            while len(self.requests) < n:
                left = deadline - time.monotonic()
                assert left > 0, f"expected {n} pushes, got {len(self.requests)}"
                self.changed.wait(left)


def header_text(value: str) -> str:
    return str(email.header.make_header(email.header.decode_header(value)))


def inc_json(iid: str = "inc-1", **over: Any) -> dict[str, Any]:
    kw = valid_incident_kwargs(**{"incident_id": iid, "site_id": SITE, **over})
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}


def make_notifier(
    repo: Repository,
    fake: FakeNtfy,
    clock: FakeClock,
    settings: NotifySettings = NTFY,
    **kw: Any,
) -> Notifier:
    # The periodic sweeper is effectively off; tests call sweep() after advancing the clock.
    opts: dict[str, Any] = {"snapshot_wait": 0.3, "sweep_interval": 3600.0}
    opts.update(kw)
    return Notifier(settings, repo, clock, transport=fake.transport(), **opts)


@pytest.fixture
def fake() -> FakeNtfy:
    return FakeNtfy()


@pytest.fixture
def push_app(settings: ConsoleSettings, clock: FakeClock, fake: FakeNtfy) -> Callable[..., FastAPI]:
    def make(notify: NotifySettings = NTFY, **kw: Any) -> FastAPI:
        cfg = replace(settings, notify=notify)
        return create_app(
            cfg, clock, notifier_factory=lambda r: make_notifier(r, fake, clock, notify, **kw)
        )

    return make


@pytest.fixture
def pclient(push_app: Callable[..., FastAPI]) -> Iterator[TestClient]:
    with TestClient(push_app()) as c:  # lifespan starts the notifier worker
        yield c


def put(c: TestClient, hdr: Any, body: dict[str, Any]) -> httpx.Response:
    r = c.put(f"/api/v1/ingest/incidents/{body['incident_id']}", json=body, headers=hdr(SITE))
    assert r.status_code == 200, r.text
    return r


def put_snapshot(c: TestClient, hdr: Any, iid: str = "inc-1") -> None:
    r = c.put(
        f"/api/v1/ingest/incidents/{iid}/snapshot",
        content=JPEG,
        headers={**hdr(SITE), "content-type": "image/jpeg"},
    )
    assert r.status_code == 200, r.text


def settle() -> None:
    time.sleep(0.5)  # longer than snapshot_wait: any push that would happen has happened


def audit_actions(repo: Repository) -> list[str]:
    return [e["action"] for e in repo.list_audit() if e["actor"] == "system:notify"]


# --- trigger ---------------------------------------------------------------------------


def test_new_alert_pushes_once(pclient: TestClient, hdr: Any, fake: FakeNtfy) -> None:
    put(pclient, hdr, inc_json())
    fake.wait_for(1)
    req = fake.requests[0]
    assert req.method == "PUT"
    assert str(req.url) == "http://ntfy/" + TOPIC  # httpx drops the default :80
    assert header_text(req.headers["Title"]) == "Wardline · ALERT · construction-b · front"
    assert req.headers["Priority"] == "high"
    assert req.headers["Tags"] == "rotating_light"
    assert req.headers["Click"] == "http://127.0.0.1:8080/#incident=inc-1"
    settle()
    assert len(fake.requests) == 1
    repo: Repository = pclient.app.state.repo  # type: ignore[attr-defined]
    assert audit_actions(repo) == ["push sent"]
    assert repo.get_incident("inc-1") is not None


@pytest.mark.parametrize("verdict", ["REVIEW", "DISMISSED"])
def test_review_and_dismissed_do_not_push(
    pclient: TestClient, hdr: Any, fake: FakeNtfy, verdict: str
) -> None:
    put(pclient, hdr, inc_json(verdict=verdict))
    settle()
    assert fake.requests == []


def test_raise_review_to_alert_pushes_once(pclient: TestClient, hdr: Any, fake: FakeNtfy) -> None:
    put(pclient, hdr, inc_json(verdict="REVIEW", seq=1))
    # The guard acknowledges the REVIEW; the raise to ALERT reopens it (R29) and pushes.
    repo: Repository = pclient.app.state.repo  # type: ignore[attr-defined]
    repo.apply_guard_action(
        "inc-1",
        action="acknowledge",
        new_status="acknowledged",
        actor="op",
        note="",
        reason=None,
        seen_verdict=Verdict.REVIEW,
    )
    put(pclient, hdr, inc_json(verdict="ALERT", seq=2))
    inc = repo.get_incident("inc-1")
    assert inc is not None and inc.status == "open"  # reopened
    put(pclient, hdr, inc_json(verdict="ALERT", seq=3))
    fake.wait_for(1)
    settle()
    assert len(fake.requests) == 1


def test_repeat_alert_upserts_do_not_push_again(
    pclient: TestClient, hdr: Any, fake: FakeNtfy
) -> None:
    put(pclient, hdr, inc_json(seq=1))
    put(pclient, hdr, inc_json(seq=2))
    put(pclient, hdr, inc_json(seq=2))  # stale duplicate
    fake.wait_for(1)
    settle()
    assert len(fake.requests) == 1


def test_restart_does_not_push_again(
    push_app: Callable[..., FastAPI], hdr: Any, fake: FakeNtfy
) -> None:
    with TestClient(push_app()) as c:
        put(c, hdr, inc_json(seq=1))
        fake.wait_for(1)
    with TestClient(push_app()) as c:  # same data dir: a restarted console
        put(c, hdr, inc_json(seq=2))
        put(c, hdr, inc_json(seq=3, verdict="ALERT"))
        settle()
    assert len(fake.requests) == 1


def test_each_alert_incident_pushes(pclient: TestClient, hdr: Any, fake: FakeNtfy) -> None:
    put(pclient, hdr, inc_json("inc-1"))
    put(pclient, hdr, inc_json("inc-2"))
    fake.wait_for(2)
    settle()
    assert len(fake.requests) == 2


# --- message ---------------------------------------------------------------------------


def test_snapshot_attached_when_stored_in_time(
    pclient: TestClient, hdr: Any, fake: FakeNtfy
) -> None:
    put(pclient, hdr, inc_json())
    put_snapshot(pclient, hdr)  # arrives after the ALERT, inside the wait window
    fake.wait_for(1)
    req = fake.requests[0]
    assert req.headers["Filename"] == "snapshot.jpg"
    assert fake.bodies[0] == JPEG
    body = header_text(req.headers["Message"])
    assert "Rule: night-person" in body and "person at night" in body


def test_snapshot_stored_before_alert_is_attached(
    pclient: TestClient, hdr: Any, fake: FakeNtfy
) -> None:
    put_snapshot(pclient, hdr)
    put(pclient, hdr, inc_json())
    fake.wait_for(1)
    assert fake.bodies[0] == JPEG


def test_snapshot_too_late_is_left_out(
    push_app: Callable[..., FastAPI], hdr: Any, fake: FakeNtfy
) -> None:
    with TestClient(push_app(snapshot_wait=0.2)) as c:
        put(c, hdr, inc_json())
        fake.wait_for(1)
        put_snapshot(c, hdr)
        settle()
    assert len(fake.requests) == 1  # only one message, sent without the snapshot
    req = fake.requests[0]
    assert "Filename" not in req.headers
    assert "Message" not in req.headers
    assert "Rule: night-person" in fake.bodies[0].decode()


def test_body_shows_demo_time_and_site_local_time(repo: Repository) -> None:
    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(site_id=SITE, demo_time=True)))
    inc = repo.get_incident("inc-1")
    assert inc is not None
    msg = alert_message(inc, "Construction B", "America/Chicago", "")
    assert msg.title == "Wardline · ALERT · Construction B · front"
    assert "DEMO TIME" in msg.body
    assert "5:00 PM CST" in msg.body  # 23:00 UTC in the site's zone
    assert msg.click is None
    plain = alert_message(replace(inc, demo_time=False), "B", "UTC", "")
    assert "DEMO TIME" not in plain.body


def test_body_says_times_approximate_with_clock_skew(repo: Repository) -> None:

    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(site_id=SITE)))
    inc = repo.get_incident("inc-1")
    assert inc is not None
    assert "approximate" not in alert_message(inc, "B", "UTC", "").body
    assert "times approximate" in alert_message(replace(inc, clock_skew=True), "B", "UTC", "").body


def test_reasons_are_capped(repo: Repository) -> None:

    reasons = [f"reason {i}" for i in range(6)]
    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(site_id=SITE, reasons=reasons)))
    inc = repo.get_incident("inc-1")
    assert inc is not None
    body = alert_message(inc, "B", "UTC", "").body
    assert "reason 2" in body and "reason 3" not in body


# --- delivery: persisted state, retries, fairness, restart ------------------------------


def claim(repo: Repository, clock: FakeClock, iid: str = "inc-1", site: str = SITE) -> None:
    kw = valid_incident_kwargs(incident_id=iid, site_id=site)
    repo.upsert_incident(IncidentUpsert(**kw), clock.now())
    assert repo.claim_push(iid, clock.now())


def notify_audit(repo: Repository) -> list[dict[str, Any]]:
    return [e for e in reversed(repo.list_audit()) if e["actor"] == "system:notify"]


async def settle_rounds(
    n: Notifier, clock: FakeClock, rounds: int = 6, step: float = 200.0
) -> None:
    """Let retries come due: advance the clock past each backoff and sweep."""
    await n.idle()
    for _ in range(rounds):
        clock.advance(step)
        await n.sweep()
        await n.idle()


def run_one(
    repo: Repository,
    fake: FakeNtfy,
    clock: FakeClock,
    settings: NotifySettings = NTFY,
    step: float = 200.0,
    **kw: Any,
) -> None:
    claim(repo, clock)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, settings, snapshot_wait=0.0, **kw)
        await n.start()
        n.alert("inc-1", SITE)
        await settle_rounds(n, clock, step=step)
        await n.stop()

    asyncio.run(main())


@pytest.mark.parametrize(
    "failure",
    [503, 500, 429, httpx.ConnectError("refused"), httpx.ConnectTimeout("slow connect")],
)
def test_retries_on_5xx_429_and_connect_errors(
    repo: Repository, clock: FakeClock, failure: int | Exception
) -> None:
    fake = FakeNtfy([failure, failure])
    run_one(repo, fake, clock)
    assert len(fake.requests) == 3
    entries = notify_audit(repo)
    assert [e["action"] for e in entries] == ["push failed", "push failed", "push sent"]
    assert [e["detail"]["attempt"] for e in entries] == [1, 2, 3]
    assert entries[0]["detail"]["final"] is False and entries[0]["detail"]["retry_in_s"] == 15
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "sent" and push["attempts"] == 3


def test_gives_up_after_three_attempts(
    repo: Repository, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([502] * 6)
    with caplog.at_level(logging.WARNING):
        run_one(repo, fake, clock)
    assert len(fake.requests) == 3  # first try + 2 retries (R40/R41)
    entries = notify_audit(repo)
    assert [e["detail"]["final"] for e in entries] == [False, False, True]
    assert entries[-1]["detail"]["status"] == 502
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "failed"
    assert "giving up" in caplog.text


def test_retries_stay_within_max_age(repo: Repository, clock: FakeClock) -> None:
    fake = FakeNtfy([503] * 6)
    # Attempt 1 at 0 s (retry at 15 s fits in 70 s); attempt 2 at 20 s, its retry at 80 s does not.
    run_one(repo, fake, clock, step=20.0, max_age=timedelta(seconds=70))
    assert len(fake.requests) == 2
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "failed"


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("no answer"),
        httpx.RemoteProtocolError("dropped"),
        httpx.ReadError("reset"),
        httpx.WriteTimeout("slow write"),
    ],
)
def test_read_phase_errors_are_final_outcome_unknown(
    repo: Repository, clock: FakeClock, error: Exception
) -> None:
    """The request may have reached ntfy: never resend (same rule as a restart mid-send)."""
    fake = FakeNtfy([error])
    run_one(repo, fake, clock)
    assert len(fake.requests) == 1
    entries = notify_audit(repo)
    assert [e["action"] for e in entries] == ["push failed"]
    assert entries[0]["detail"]["final"] is True
    assert entries[0]["detail"]["status"].startswith("outcome unknown: ")
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "failed"


@pytest.mark.parametrize("status", [400, 401, 403, 413])
def test_no_retry_on_4xx(
    repo: Repository, clock: FakeClock, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([status])
    with caplog.at_level(logging.WARNING):
        run_one(repo, fake, clock)
    assert len(fake.requests) == 1
    entries = notify_audit(repo)
    assert [e["action"] for e in entries] == ["push failed"]
    assert entries[0]["detail"] == {"status": status, "attempt": 1, "final": True}
    assert str(status) in caplog.text and "not retried" in caplog.text


def test_no_duplicate_after_success(repo: Repository, clock: FakeClock) -> None:
    fake = FakeNtfy()
    claim(repo, clock)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0)
        await n.start()
        n.alert("inc-1", SITE)
        await n.idle()
        n.alert("inc-1", SITE)  # a stray second call
        await settle_rounds(n, clock)
        await n.stop()
        n2 = make_notifier(repo, fake, clock, snapshot_wait=0.0)  # restart
        await n2.start()
        await settle_rounds(n2, clock)
        await n2.stop()

    asyncio.run(main())
    assert len(fake.requests) == 1
    assert repo.claim_push("inc-1", clock.now()) is False


def test_flood_from_one_site_does_not_block_another(repo: Repository, clock: FakeClock) -> None:
    gate = threading.Event()
    order: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        while not gate.is_set():  # async wait: the event loop keeps running
            await asyncio.sleep(0.005)
        order.append(header_text(request.headers["Title"]))
        return httpx.Response(200)

    flood = [f"a-{i}" for i in range(10)]
    for iid in flood:
        claim(repo, clock, iid, "warehouse-a")
    claim(repo, clock, "b-0", SITE)
    settings = replace(NTFY, attach_snapshot=False)

    async def main() -> None:
        n = Notifier(
            settings,
            repo,
            clock,
            transport=httpx.MockTransport(handler),
            workers=1,
            per_site_queue=3,
            sweep_interval=3600.0,
        )
        await n.start()
        for iid in flood:
            n.alert(iid, "warehouse-a")
        await asyncio.sleep(0.05)
        n.alert("b-0", SITE)  # arrives after the whole flood
        await asyncio.sleep(0.05)
        gate.set()
        await n.idle()
        assert sum(1 for t in order if t.endswith(SITE + " · front")) == 1
        # Site B is served within the first round-robin turns, not after site A's flood.
        assert any(SITE in t for t in order[:3]), order
        await settle_rounds(n, clock, rounds=4)  # deferred site A pushes come back
        await n.stop()

    asyncio.run(main())
    states = {i: (repo.get_push(i) or {}).get("state") for i in [*flood, "b-0"]}
    assert set(states.values()) == {"sent"}, states
    assert len(order) == 11  # each exactly once
    deferred = [e for e in notify_audit(repo) if e["action"] == "push deferred"]
    assert deferred and all(e["incident_id"].startswith("a-") for e in deferred)


def test_deferred_or_unstarted_push_is_retried_by_sweeper(
    repo: Repository, clock: FakeClock
) -> None:
    """alert() while the notifier is not running (or a deferral) is not lost."""
    fake = FakeNtfy()
    claim(repo, clock)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0)
        n.alert("inc-1", SITE)  # not started yet: nothing scheduled
        await n.start()
        await n.idle()
        assert fake.requests == []  # brand-new push: left to the live path for a moment
        clock.advance(30)
        await n.sweep()
        await n.idle()
        await n.stop()

    asyncio.run(main())
    assert len(fake.requests) == 1
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "sent"


def test_restart_marks_in_flight_push_failed_and_resumes_pending(
    repo: Repository, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy()
    claim(repo, clock, "inc-1")
    claim(repo, clock, "inc-2")
    assert repo.begin_push_attempt("inc-1") == 1  # console "crashed" while sending inc-1
    clock.advance(60)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0)
        await n.start()  # recovery + first sweep
        await n.idle()
        await n.stop()

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    p1, p2 = repo.get_push("inc-1"), repo.get_push("inc-2")
    assert p1 is not None and p1["state"] == "failed"
    assert p2 is not None and p2["state"] == "sent"
    assert len(fake.requests) == 1  # only inc-2: no possible duplicate for inc-1
    failed = [e for e in notify_audit(repo) if e["incident_id"] == "inc-1"]
    assert failed[0]["action"] == "push failed" and failed[0]["detail"]["final"] is True
    assert "outcome unknown" in failed[0]["detail"]["status"]


def test_pending_push_older_than_max_age_expires(repo: Repository, clock: FakeClock) -> None:
    fake = FakeNtfy()
    claim(repo, clock)
    clock.advance(11 * 60)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0)
        await n.start()
        await n.idle()
        await n.stop()

    asyncio.run(main())
    assert fake.requests == []
    entries = notify_audit(repo)
    assert entries[0]["detail"]["status"] == "expired"
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "failed"


def test_snapshot_wait_does_not_occupy_a_worker(
    repo: Repository, clock: FakeClock, tmp_path: Path
) -> None:
    """One worker; incident 1 waits for its snapshot while incident 2 (snapshot stored) goes."""
    fake = FakeNtfy()
    claim(repo, clock, "inc-1")
    claim(repo, clock, "inc-2")

    async def main(tmp: Path) -> None:
        stored = store_media(tmp, SITE, "inc-2", "snapshot.jpg", JPEG)
        repo.save_media("inc-2", SITE, "snapshot", str(stored), len(JPEG))
        n = make_notifier(repo, fake, clock, workers=1, snapshot_wait=2.0)
        await n.start()
        n.alert("inc-1", SITE)
        n.alert("inc-2", SITE)
        t0 = time.monotonic()
        while len(fake.requests) < 1 and time.monotonic() - t0 < 1.5:
            await asyncio.sleep(0.01)
        assert len(fake.requests) == 1 and time.monotonic() - t0 < 1.5
        assert fake.bodies[0] == JPEG  # inc-2, with its snapshot, did not wait behind inc-1
        n.snapshot_stored("inc-1")  # no snapshot file, but it ends the wait early
        await n.idle()
        await n.stop()

    asyncio.run(main(tmp_path))
    assert len(fake.requests) == 2


def test_attach_snapshot_off_sends_text_only_without_waiting(
    push_app: Callable[..., FastAPI], hdr: Any, fake: FakeNtfy
) -> None:
    app = push_app(notify=replace(NTFY, attach_snapshot=False), snapshot_wait=5.0)
    with TestClient(app) as c:
        put_snapshot(c, hdr)
        t0 = time.monotonic()
        put(c, hdr, inc_json())
        fake.wait_for(1, timeout=2.0)
        assert time.monotonic() - t0 < 2.0  # no snapshot wait at all
    assert "Filename" not in fake.requests[0].headers
    assert "Rule: night-person" in fake.bodies[0].decode()


def test_alert_does_not_block_the_caller(repo: Repository, clock: FakeClock) -> None:
    """A hung ntfy server must not slow ingest: alert() only schedules."""
    gate = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        gate.wait(2)
        return httpx.Response(200)

    claim(repo, clock)

    async def main() -> None:
        n = Notifier(NTFY, repo, clock, transport=httpx.MockTransport(slow), snapshot_wait=0.0)
        await n.start()
        t0 = time.monotonic()
        await asyncio.to_thread(n.alert, "inc-1", SITE)
        assert time.monotonic() - t0 < 0.5
        gate.set()
        await n.idle()
        await n.stop()

    asyncio.run(main())


# --- auth and secrets ------------------------------------------------------------------


def test_basic_auth_header_and_password_never_logged(
    repo: Repository, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([503, 401])
    with caplog.at_level(logging.DEBUG):
        run_one(repo, fake, clock)
    expected = base64.b64encode(f"sitewatch-pub:{PASSWORD}".encode()).decode()
    assert fake.requests[0].headers["Authorization"] == f"Basic {expected}"
    assert PASSWORD not in caplog.text and expected not in caplog.text
    assert "push" in caplog.text
    for e in repo.list_audit():
        assert PASSWORD not in str(e)


def test_bearer_token_preferred_and_never_logged(
    repo: Repository, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([httpx.ConnectError(f"boom http://x:{TOKEN}@ntfy"), 403])
    settings = replace(NTFY, token=TOKEN)
    with caplog.at_level(logging.DEBUG):
        run_one(repo, fake, clock, settings)
    assert fake.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in caplog.text
    assert PASSWORD not in caplog.text


def test_settings_repr_hides_secrets() -> None:
    text = repr(replace(NTFY, token=TOKEN))
    assert TOKEN not in text and PASSWORD not in text


# --- configuration ---------------------------------------------------------------------


def test_off_when_ntfy_url_unset(client: TestClient, hdr: Any, app: FastAPI) -> None:
    assert NotifySettings.from_env({}).enabled is False
    notifier: Notifier = app.state.notifier
    assert notifier.enabled is False
    r = client.put(
        "/api/v1/ingest/incidents/inc-1",
        json=inc_json(),
        headers=hdr(SITE),
    )
    assert r.status_code == 200
    assert audit_actions(app.state.repo) == []


def test_from_env_reads_all_variables() -> None:
    s = NotifySettings.from_env(
        {
            "NTFY_URL": "http://ntfy:80/",
            "NTFY_TOPIC": TOPIC,
            "NTFY_PUBLISHER_TOKEN": TOKEN,
            "NTFY_PUBLISHER_USER": "pub",
            "NTFY_PUBLISHER_PASSWORD": PASSWORD,
            "CONSOLE_PUBLIC_URL": "http://127.0.0.1:8080/",
            "NTFY_BIND": "100.101.102.103",
            "NTFY_ATTACH_SNAPSHOT": "false",
        }
    )
    assert s.enabled and s.url == "http://ntfy:80" and s.topic == TOPIC
    assert s.token == TOKEN and s.user == "pub" and s.password == PASSWORD
    assert s.public_url == "http://127.0.0.1:8080"
    assert s.bind == "100.101.102.103" and s.attach_snapshot is False
    assert s.allow_cleartext_lan is False
    s.validate()
    defaults = NotifySettings.from_env({"NTFY_URL": "http://ntfy:80"})
    assert defaults.bind == "127.0.0.1" and defaults.attach_snapshot is True


BASE = {"NTFY_URL": "http://ntfy:80", "NTFY_TOPIC": TOPIC, "NTFY_PUBLISHER_TOKEN": TOKEN}


@pytest.mark.parametrize(
    ("env", "needle"),
    [
        ({"NTFY_URL": "http://ntfy:80"}, "NTFY_TOPIC"),
        ({**BASE, "NTFY_TOPIC": "a/b"}, "NTFY_TOPIC"),
        ({**BASE, "NTFY_TOPIC": "sitewatch-change-me"}, "placeholder"),
        ({**BASE, "NTFY_TOPIC": "sitewatch-0123456789abc"}, "24"),  # 23 chars
        ({**BASE, "NTFY_PUBLISHER_TOKEN": ""}, "NTFY_PUBLISHER_USER"),
        ({**BASE, "NTFY_BIND": "0.0.0.0"}, "wildcard"),
        ({**BASE, "NTFY_BIND": "0.0.0.0", "NTFY_ALLOW_CLEARTEXT_LAN": "true"}, "wildcard"),
        ({**BASE, "NTFY_BIND": "::"}, "wildcard"),
        ({**BASE, "NTFY_BIND": "192.168.1.20"}, "NTFY_ALLOW_CLEARTEXT_LAN"),
        ({**BASE, "NTFY_BIND": "10.0.0.5"}, "Tailscale"),
        ({**BASE, "NTFY_BIND": "100.128.0.1"}, "cleartext"),  # just outside 100.64.0.0/10
        ({**BASE, "NTFY_BIND": "laptop.local"}, "IP address"),
        # R41: the console->ntfy URL and the phone-facing URL are gated too.
        ({**BASE, "NTFY_URL": "http://192.168.1.20:2586"}, "NTFY_URL is a LAN address"),
        ({**BASE, "NTFY_URL": "http://ntfy.example.org"}, "NTFY_URL uses a host name over plain"),
        ({**BASE, "NTFY_BASE_URL": "http://laptop.lan:2586"}, "uses a host name over plain HTTP"),
        ({**BASE, "NTFY_BASE_URL": "http://192.168.1.20:2586"}, "NTFY_BASE_URL is a LAN"),
        ({**BASE, "NTFY_URL": "http://0.0.0.0:2586"}, "wildcard"),
        ({**BASE, "CONSOLE_PUBLIC_URL": "http://konsole.bü/"}, "CONSOLE_PUBLIC_URL"),
        ({**BASE, "CONSOLE_PUBLIC_URL": "ftp://127.0.0.1"}, "CONSOLE_PUBLIC_URL"),
        ({**BASE, "CONSOLE_PUBLIC_URL": "127.0.0.1:8080"}, "CONSOLE_PUBLIC_URL"),
    ],
)
def test_unsafe_or_incomplete_config_fails_fast(env: dict[str, str], needle: str) -> None:
    with pytest.raises(ValueError) as exc:
        NotifySettings.from_env(env).validate()
    assert needle in str(exc.value)
    assert TOKEN not in str(exc.value)


@pytest.mark.parametrize(
    "bind", ["127.0.0.1", "127.0.0.2", "::1", "100.64.0.1", "100.100.1.2", "100.127.255.254"]
)
def test_loopback_and_tailscale_binds_are_accepted(bind: str) -> None:
    s = NotifySettings.from_env({**BASE, "NTFY_BIND": bind})
    s.validate()
    assert s.transport_warning() is None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:2586",
        "http://100.101.102.103:2586",
        "https://ntfy.example.org",
        "https://192.168.1.20:2586",
    ],
)
def test_safe_ntfy_urls_are_accepted(url: str) -> None:
    s = NotifySettings.from_env({**BASE, "NTFY_URL": url, "NTFY_BASE_URL": url})
    s.validate()
    assert s.transport_warning() is None


def test_compose_service_name_is_internal_only_for_the_console_ntfy_url() -> None:
    assert url_class("http://ntfy:80", allow_internal=True) == "internal"
    assert url_class("http://ntfy:80") == "compose"
    assert url_class("http://NTFY:2586/") == "compose"
    s = NotifySettings.from_env({**BASE, "NTFY_URL": "http://ntfy:80"})
    s.validate()  # the console, inside compose
    assert s.public_base_url == "http://127.0.0.1:2586"  # never the compose URL


@pytest.mark.parametrize("flag", ["false", "true"])
def test_base_url_on_the_compose_service_name_is_refused(flag: str) -> None:
    env = {**BASE, "NTFY_BASE_URL": "http://ntfy:80", "NTFY_ALLOW_CLEARTEXT_LAN": flag}
    with pytest.raises(ValueError) as exc:
        NotifySettings.from_env(env).validate()
    assert "NTFY_BASE_URL must not use the compose service name" in str(exc.value)


def test_lan_ntfy_url_needs_flag_and_is_named_in_the_warning() -> None:
    env = {**BASE, "NTFY_BASE_URL": "http://192.168.1.20:2586"}
    s = NotifySettings.from_env({**env, "NTFY_ALLOW_CLEARTEXT_LAN": "true"})
    s.validate()
    warning = s.transport_warning()
    assert warning is not None and "NTFY_BASE_URL" in warning and "NTFY_URL," not in warning


def test_cleartext_lan_needs_flag_and_warns_every_start(
    repo: Repository, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    s = NotifySettings.from_env(
        {**BASE, "NTFY_BIND": "192.168.1.20", "NTFY_ALLOW_CLEARTEXT_LAN": "true"}
    )
    s.validate()
    assert s.transport_warning() is not None

    async def main() -> None:
        for _ in range(2):
            n = Notifier(s, repo, clock, transport=FakeNtfy().transport())
            await n.start()
            await n.stop()

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    warnings = [r for r in caplog.records if "CLEARTEXT LAN MODE" in r.getMessage()]
    assert len(warnings) == 2 and all(r.levelno == logging.WARNING for r in warnings)


def test_create_app_refuses_unsafe_push_config(settings: ConsoleSettings, clock: FakeClock) -> None:
    with pytest.raises(ValueError):
        create_app(replace(settings, notify=replace(NTFY, bind="192.168.1.20")), clock)


def test_header_shows_push_state(push_app: Callable[..., FastAPI], client: TestClient) -> None:
    def page(c: TestClient) -> str:
        c.post("/login", data={"user": "op", "password": "correct-horse"})
        return c.get("/").text

    # Same grammar as the console's "Sound on" toggle.
    assert ">Push off<" in page(client) and "Push:" not in page(client)
    with TestClient(push_app()) as c:
        assert ">Push on<" in page(c)


# --- request building and the CLI test push --------------------------------------------


def test_build_request_ascii_headers_and_text_body() -> None:
    msg = PushMessage(title="ALERT · Site é · cam", body="line 1\nline 2 · ü")
    url, headers, content = build_request(NTFY, msg)
    assert url == "http://ntfy:80/" + TOPIC
    for v in headers.values():
        v.encode("ascii")  # every header is plain ASCII (RFC 2047 for the rest)
    assert header_text(headers["Title"]) == "ALERT · Site é · cam"
    assert content == "line 1\nline 2 · ü".encode()


def test_build_request_with_attachment_puts_text_in_message_header() -> None:
    msg = PushMessage(title="t", body="multi\nline", attachment=JPEG)
    _, headers, content = build_request(NTFY, msg, base_url="http://192.168.1.20:2586")
    assert content == JPEG
    assert headers["Filename"] == "snapshot.jpg"
    assert header_text(headers["Message"]) == "multi\nline"


def test_send_test_push(fake: FakeNtfy) -> None:
    status = send_test_push(NTFY, base_url="http://127.0.0.1:2586", transport=fake.transport())
    assert status == 200
    req = fake.requests[0]
    assert str(req.url) == "http://127.0.0.1:2586/" + TOPIC
    assert header_text(req.headers["Title"]) == "Wardline test"
    assert "SiteWatch" not in push_test_message().body
    assert "Wardline" in push_test_message().body


def test_cli_push_test_requires_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sitewatch import cli

    for var in ("NTFY_URL", "NTFY_BASE_URL", "NTFY_TOPIC"):
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["push-test"]) == 1
    assert "NTFY_URL" in capsys.readouterr().err


def push_env(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    for var in ("NTFY_BIND", "NTFY_ALLOW_CLEARTEXT_LAN", "NTFY_PUBLISHER_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NTFY_URL", "http://ntfy:80")
    monkeypatch.setenv("NTFY_BASE_URL", "http://127.0.0.1:2586")
    monkeypatch.setenv("NTFY_TOPIC", TOPIC)
    monkeypatch.setenv("NTFY_PUBLISHER_USER", "pub")
    monkeypatch.setenv("NTFY_PUBLISHER_PASSWORD", PASSWORD)
    for k, v in extra.items():
        monkeypatch.setenv(k, v)


def test_cli_push_test_refuses_cleartext_lan_without_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sitewatch import cli

    push_env(monkeypatch, NTFY_BIND="192.168.1.20", NTFY_BASE_URL="http://192.168.1.20:2586")
    assert cli.main(["push-test"]) == 1
    assert "NTFY_ALLOW_CLEARTEXT_LAN" in capsys.readouterr().err


def test_cli_push_test_warns_in_cleartext_lan_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fake: FakeNtfy
) -> None:
    from sitewatch import cli
    from sitewatch.console import notify

    push_env(monkeypatch, NTFY_BIND="192.168.1.20", NTFY_ALLOW_CLEARTEXT_LAN="true")
    real = notify.send_test_push
    monkeypatch.setattr(
        notify,
        "send_test_push",
        lambda s, b, transport=None: real(s, b, transport=fake.transport()),
    )
    assert cli.main(["push-test"]) == 0
    assert "WARNING: CLEARTEXT LAN MODE" in capsys.readouterr().err


def test_cli_push_test_defaults_to_localhost_never_the_compose_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fake: FakeNtfy
) -> None:
    from sitewatch import cli
    from sitewatch.console import notify

    push_env(monkeypatch)
    monkeypatch.delenv("NTFY_BASE_URL")  # only NTFY_URL=http://ntfy:80 is set
    real = notify.send_test_push
    monkeypatch.setattr(
        notify,
        "send_test_push",
        lambda s, b, transport=None: real(s, b, transport=fake.transport()),
    )
    assert cli.main(["push-test"]) == 0
    assert str(fake.requests[0].url) == "http://127.0.0.1:2586/" + TOPIC
    assert "127.0.0.1:2586" in capsys.readouterr().out


def test_cli_push_test_refuses_the_compose_service_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fake: FakeNtfy
) -> None:
    from sitewatch import cli
    from sitewatch.console import notify

    push_env(monkeypatch, NTFY_BASE_URL="http://ntfy:80", NTFY_ALLOW_CLEARTEXT_LAN="true")
    monkeypatch.setattr(notify, "send_test_push", lambda *a, **k: pytest.fail("sent"))  # type: ignore[misc]
    assert cli.main(["push-test"]) == 1
    err = capsys.readouterr().err
    assert "compose service name" in err and PASSWORD not in err
    assert fake.requests == []


def test_cli_push_test_reports_status_without_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fake: FakeNtfy
) -> None:
    from sitewatch import cli
    from sitewatch.console import notify

    push_env(monkeypatch)
    real = notify.send_test_push
    seen: dict[str, Any] = {}

    def fake_send(settings: NotifySettings, base_url: str, transport: Any = None) -> int:
        seen["base_url"] = base_url
        return real(settings, base_url, transport=fake.transport())

    monkeypatch.setattr(notify, "send_test_push", fake_send)
    assert cli.main(["push-test"]) == 0
    out = capsys.readouterr()
    assert seen["base_url"] == "http://127.0.0.1:2586"  # the published URL, reachable from host
    assert "200" in out.out and PASSWORD not in out.out + out.err


def test_snapshot_file_read_failure_still_pushes(
    pclient: TestClient, hdr: Any, fake: FakeNtfy, tmp_path: Path
) -> None:
    put_snapshot(pclient, hdr)
    repo: Repository = pclient.app.state.repo  # type: ignore[attr-defined]
    media = repo.get_media("inc-1", "snapshot")
    assert media is not None
    Path(media.path).unlink()
    put(pclient, hdr, inc_json())
    fake.wait_for(1)
    assert "Filename" not in fake.requests[0].headers


# --- R41: abnormal exits, attachments, audit volume, sweep fairness, stop ---------------


def test_unexpected_exception_fails_and_audits_the_push(repo: Repository, clock: FakeClock) -> None:
    fake = FakeNtfy([UnicodeEncodeError("ascii", "ü", 0, 1, "boom")])  # not an httpx error
    run_one(repo, fake, clock)
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "failed"
    entries = notify_audit(repo)
    assert [e["action"] for e in entries] == ["push failed"]
    assert entries[0]["detail"] == {
        "status": "internal error: UnicodeEncodeError",
        "attempt": 1,
        "final": True,
    }
    assert len(fake.requests) == 1  # not retried, and not stuck in 'sending'


def test_click_header_is_encoded() -> None:
    msg = PushMessage(title="t", body="b", click="http://127.0.0.1:8080/#incident=inc-1")
    _, headers, _ = build_request(NTFY, msg)
    assert headers["Click"] == "http://127.0.0.1:8080/#incident=inc-1"
    _, headers, _ = build_request(NTFY, replace(msg, click="http://x/#ü"))
    headers["Click"].encode("ascii")


def test_sweeper_fails_abandoned_sending_rows(repo: Repository, clock: FakeClock) -> None:
    fake = FakeNtfy()
    claim(repo, clock)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0)
        await n.start()
        await n.idle()
        claim(repo, clock, "inc-2")
        assert repo.begin_push_attempt("inc-2") == 1  # 'sending', but no worker has it
        clock.advance(10)
        await n.sweep()
        p2 = repo.get_push("inc-2")
        assert p2 is not None and p2["state"] == "sending"  # not stale yet (5 s + 30 s)
        clock.advance(40)
        await n.sweep()
        await n.stop()

    asyncio.run(main())
    p2 = repo.get_push("inc-2")
    assert p2 is not None and p2["state"] == "failed"
    entries = [e for e in notify_audit(repo) if e["incident_id"] == "inc-2"]
    assert entries[-1]["detail"]["status"] == "outcome unknown: attempt abandoned"
    assert entries[-1]["detail"]["final"] is True


def with_snapshot(repo: Repository, tmp_path: Path, iid: str, site: str = SITE) -> None:
    stored = store_media(tmp_path, site, iid, "snapshot.jpg", JPEG)
    assert repo.save_media(iid, site, "snapshot", str(stored), len(JPEG))


@pytest.mark.parametrize(
    "rejection",
    [
        httpx.Response(413, json={"code": 41301, "http": 413, "error": "attachment too large"}),
        httpx.Response(413, text="Request Entity Too Large"),
        httpx.Response(400, json={"code": 40014, "http": 400, "error": "attachments not allowed"}),
        httpx.Response(429, json={"code": 42905, "http": 429, "error": "daily bandwidth"}),
    ],
)
def test_rejected_attachment_is_resent_text_only(
    repo: Repository, clock: FakeClock, tmp_path: Path, rejection: httpx.Response
) -> None:
    fake = FakeNtfy([rejection])
    claim(repo, clock)
    with_snapshot(repo, tmp_path, "inc-1")
    run_one_claimed(repo, fake, clock)
    assert len(fake.requests) == 2
    assert fake.bodies[0] == JPEG and "Filename" in fake.requests[0].headers
    assert "Filename" not in fake.requests[1].headers  # same push, text-only
    entries = notify_audit(repo)
    assert [e["action"] for e in entries] == ["push sent"]
    assert entries[0]["detail"]["snapshot"] is False
    assert entries[0]["detail"]["attachment_rejected"] == rejection.status_code
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "sent" and push["attempts"] == 1


def test_plain_429_without_attachment_code_is_retried(
    repo: Repository, clock: FakeClock, tmp_path: Path
) -> None:
    fake = FakeNtfy([httpx.Response(429, json={"code": 42901, "error": "too many requests"})])
    claim(repo, clock)
    with_snapshot(repo, tmp_path, "inc-1")
    run_one_claimed(repo, fake, clock)
    assert len(fake.requests) == 2
    assert "Filename" in fake.requests[1].headers  # retried as is, later


def run_one_claimed(repo: Repository, fake: FakeNtfy, clock: FakeClock, **kw: Any) -> None:
    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0, **kw)
        await n.start()
        n.alert("inc-1", SITE)
        await settle_rounds(n, clock)
        await n.stop()

    asyncio.run(main())


def test_site_attachment_budget_then_text_only_audited_once(
    repo: Repository, clock: FakeClock, tmp_path: Path
) -> None:
    fake = FakeNtfy()
    ids = [f"inc-{i}" for i in range(5)]
    for iid in ids:
        claim(repo, clock, iid)
        with_snapshot(repo, tmp_path, iid)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0, attach_budget=2, workers=1)
        await n.start()
        for iid in ids:
            n.alert(iid, SITE)
            await n.idle()
        clock.advance(3601)  # a new hour: budget back
        claim(repo, clock, "inc-9")
        with_snapshot(repo, tmp_path, "inc-9")
        n.alert("inc-9", SITE)
        await n.idle()
        await n.stop()

    asyncio.run(main())
    with_file = ["Filename" in r.headers for r in fake.requests]
    assert with_file == [True, True, False, False, False, True]
    skipped = [e for e in notify_audit(repo) if e["action"] == "push snapshot skipped"]
    assert len(skipped) == 1 and skipped[0]["detail"]["status"] == "site attachment budget"


def test_other_site_keeps_its_own_attachment_budget(
    repo: Repository, clock: FakeClock, tmp_path: Path
) -> None:
    fake = FakeNtfy()
    for iid, site in (("a-1", "warehouse-a"), ("a-2", "warehouse-a"), ("b-1", SITE)):
        claim(repo, clock, iid, site)
        with_snapshot(repo, tmp_path, iid, site)

    async def main() -> None:
        n = make_notifier(repo, fake, clock, snapshot_wait=0.0, attach_budget=1, workers=1)
        await n.start()
        for iid, site in (("a-1", "warehouse-a"), ("a-2", "warehouse-a"), ("b-1", SITE)):
            n.alert(iid, site)
            await n.idle()
        await n.stop()

    asyncio.run(main())
    assert ["Filename" in r.headers for r in fake.requests] == [True, False, True]


def test_deferral_audited_once_and_sweeper_leaves_full_sites_alone(
    repo: Repository, clock: FakeClock
) -> None:
    gate = threading.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        while not gate.is_set():
            await asyncio.sleep(0.005)
        return httpx.Response(200)

    ids = [f"a-{i}" for i in range(6)]
    for iid in ids:
        claim(repo, clock, iid, "warehouse-a")
    settings = replace(NTFY, attach_snapshot=False)

    async def main() -> None:
        n = Notifier(
            settings,
            repo,
            clock,
            transport=httpx.MockTransport(handler),
            workers=1,
            per_site_queue=2,
            sweep_interval=3600.0,
        )
        await n.start()
        for iid in ids:
            n.alert(iid, "warehouse-a")
        await asyncio.sleep(0.1)
        for _ in range(5):  # the queue stays full while the sender is blocked
            clock.advance(30)
            await n.sweep()
            await asyncio.sleep(0.02)
        gate.set()
        await settle_rounds(n, clock, rounds=4, step=30)
        await n.stop()

    asyncio.run(main())
    deferred = [e["incident_id"] for e in notify_audit(repo) if e["action"] == "push deferred"]
    # 2 fit the site queue (one of them may already be in flight); every other push is
    # deferred exactly once, however many sweeps run while the queue stays full.
    assert len(deferred) == len(set(deferred)) >= 3
    assert {(repo.get_push(i) or {}).get("state") for i in ids} == {"sent"}


def test_sweep_selects_fairly_per_site(repo: Repository, clock: FakeClock) -> None:
    """A backlog of 30 due pushes from one site must not crowd out another site's push."""
    for i in range(30):
        claim(repo, clock, f"a-{i:02d}", "warehouse-a")
    claim(repo, clock, "b-0", SITE)
    clock.advance(60)  # all due, none fresh
    rows = repo.due_pushes(clock.now(), per_site=4)
    assert [r["incident_id"] for r in rows if r["site_id"] == SITE] == ["b-0"]
    assert sum(1 for r in rows if r["site_id"] == "warehouse-a") == 4

    async def main() -> None:
        n = make_notifier(repo, FakeNtfy(), clock, workers=0, per_site_queue=3)
        await n.start()  # start-up sweep; no workers, so queues stay as admitted
        queued = {site: list(q) for site, q in n._queues.items()}  # pyright: ignore
        assert queued[SITE] == ["b-0"]
        assert len(queued["warehouse-a"]) == 3
        await n.stop()

    asyncio.run(main())
    assert not [e for e in notify_audit(repo) if e["action"] == "push deferred"]
    pending = [r for r in repo.pushes_in_state("pending") if r["last_status"] is not None]
    assert pending == []  # rows that did not fit were left untouched


def test_graceful_stop_drains_in_flight_send(repo: Repository, clock: FakeClock) -> None:
    started = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        started.set()
        time.sleep(0.3)
        return httpx.Response(200)

    claim(repo, clock)

    async def main() -> None:
        n = Notifier(NTFY, repo, clock, transport=httpx.MockTransport(slow), snapshot_wait=0.0)
        await n.start()
        n.alert("inc-1", SITE)
        while not started.is_set():
            await asyncio.sleep(0.01)
        await n.stop()

    asyncio.run(main())
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "sent"


def test_stop_after_drain_timeout_fails_and_audits(repo: Repository, clock: FakeClock) -> None:
    started = threading.Event()

    async def hang(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.sleep(10)
        return httpx.Response(200)

    claim(repo, clock)

    async def main() -> None:
        n = Notifier(
            NTFY,
            repo,
            clock,
            transport=httpx.MockTransport(hang),
            snapshot_wait=0.0,
            stop_drain=0.2,
        )
        await n.start()
        n.alert("inc-1", SITE)
        while not started.is_set():
            await asyncio.sleep(0.01)
        await n.stop()

    asyncio.run(main())
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "failed"
    entries = notify_audit(repo)
    assert entries[-1]["detail"]["status"] == "outcome unknown: console stopped during send"


def test_claim_is_part_of_the_upsert_transaction(repo: Repository, clock: FakeClock) -> None:
    review = IncidentUpsert(**valid_incident_kwargs(site_id=SITE, verdict="REVIEW"))
    assert repo.upsert_incident_push(review, clock.now(), claim_push=True) == (
        UpsertResult.APPLIED,
        False,
    )
    alert = IncidentUpsert(**valid_incident_kwargs(site_id=SITE, verdict="ALERT", seq=2))
    clock.advance(1)
    assert repo.upsert_incident_push(alert, clock.now(), claim_push=True) == (
        UpsertResult.APPLIED,
        True,
    )
    again = IncidentUpsert(**valid_incident_kwargs(site_id=SITE, verdict="ALERT", seq=3))
    clock.advance(1)
    assert repo.upsert_incident_push(again, clock.now(), claim_push=True)[1] is False
    assert repo.upsert_incident_push(again, clock.now(), claim_push=True)[0] is UpsertResult.STALE
    push = repo.get_push("inc-1")
    assert push is not None and push["state"] == "pending"


def test_notify_takes_local_time_from_timefmt_not_the_web_module() -> None:
    import ast

    import sitewatch.console.notify as notify_mod

    tree = ast.parse(Path(notify_mod.__file__).read_text(encoding="utf-8"))
    sources = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "sitewatch.console.web" not in sources
    assert "sitewatch.console.timefmt" in sources
