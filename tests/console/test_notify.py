"""Phone push for ALERTs via ntfy (Task 12b, R37). The ntfy server is faked with MockTransport."""

import asyncio
import base64
import email.header
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.db import Repository
from sitewatch.console.notify import (
    Notifier,
    PushMessage,
    alert_message,
    build_request,
    send_test_push,
)
from sitewatch.console.settings import ConsoleSettings, NotifySettings
from sitewatch.contracts import IncidentUpsert
from tests.conftest import FakeClock, valid_incident_kwargs

SITE = "construction-b"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
TOKEN = "tk_secrettoken0123456789abcdefg"
PASSWORD = "pub-password-very-secret"
NTFY = NotifySettings(
    url="http://ntfy:80",
    topic="sitewatch-test",
    user="sitewatch-pub",
    password=PASSWORD,
    public_url="http://127.0.0.1:8080",
)


class FakeNtfy:
    """Records requests; answers with the scripted statuses (then 200), or raises."""

    def __init__(self, statuses: list[int | Exception] | None = None) -> None:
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
    repo: Repository, fake: FakeNtfy, settings: NotifySettings = NTFY, **kw: Any
) -> Notifier:
    opts: dict[str, Any] = {"snapshot_wait": 0.3, "backoff": (0.0, 0.0, 0.0)}
    opts.update(kw)
    return Notifier(settings, repo, transport=fake.transport(), **opts)


@pytest.fixture
def fake() -> FakeNtfy:
    return FakeNtfy()


@pytest.fixture
def push_app(settings: ConsoleSettings, clock: FakeClock, fake: FakeNtfy) -> Callable[..., FastAPI]:
    def make(**kw: Any) -> FastAPI:
        cfg = replace(settings, notify=NTFY)
        return create_app(cfg, clock, notifier_factory=lambda r: make_notifier(r, fake, **kw))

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
    assert str(req.url) == "http://ntfy/sitewatch-test"  # httpx drops the default :80
    assert header_text(req.headers["Title"]) == "ALERT · construction-b · front"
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
        "inc-1", action="acknowledge", new_status="acknowledged", actor="op", note="", reason=None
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
    assert msg.title == "ALERT · Construction B · front"
    assert "DEMO TIME" in msg.body
    assert "17:00 CST" in msg.body  # 23:00 UTC in the site's zone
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


# --- delivery --------------------------------------------------------------------------


def run_one(repo: Repository, fake: FakeNtfy, **kw: Any) -> None:

    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(site_id=SITE)))

    async def main() -> None:
        n = make_notifier(repo, fake, snapshot_wait=0.0, **kw)
        await n.start()
        n.alert("inc-1")
        await n.drain(timeout=5)
        await n.stop()

    asyncio.run(main())


@pytest.mark.parametrize("failure", [503, 500, 429, httpx.ConnectError("refused")])
def test_retries_on_5xx_429_and_network_errors(
    repo: Repository, failure: int | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([failure, failure])
    run_one(repo, fake)
    assert len(fake.requests) == 3
    assert audit_actions(repo) == ["push sent"]


def test_gives_up_after_three_retries(repo: Repository, caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeNtfy([502, 502, 502, 502, 502])
    with caplog.at_level(logging.WARNING):
        run_one(repo, fake)
    assert len(fake.requests) == 4  # first try + 3 retries
    entries = [e for e in repo.list_audit() if e["actor"] == "system:notify"]
    assert [e["action"] for e in entries] == ["push failed"]
    assert entries[0]["detail"]["status"] == 502
    assert "push" in caplog.text


@pytest.mark.parametrize("status", [400, 401, 403, 413])
def test_no_retry_on_4xx(repo: Repository, status: int, caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeNtfy([status])
    with caplog.at_level(logging.WARNING):
        run_one(repo, fake)
    assert len(fake.requests) == 1
    entries = [e for e in repo.list_audit() if e["actor"] == "system:notify"]
    assert entries[0]["action"] == "push failed"
    assert entries[0]["detail"]["status"] == status
    assert str(status) in caplog.text


def test_full_queue_drops_and_logs(repo: Repository, caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeNtfy()

    async def main() -> None:
        n = make_notifier(repo, fake, queue_size=1, workers=0)  # nothing consumes the queue
        await n.start()
        n.alert("inc-1")
        n.alert("inc-2")
        await asyncio.sleep(0.05)  # let the thread-safe enqueue callbacks run
        await n.stop()

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert "queue full" in caplog.text and "inc-2" in caplog.text
    entries = [e for e in repo.list_audit() if e["actor"] == "system:notify"]
    assert [(e["action"], e["incident_id"]) for e in entries] == [("push failed", "inc-2")]
    assert entries[0]["detail"]["status"] == "queue full"
    assert fake.requests == []


def test_alert_does_not_block_the_caller(repo: Repository) -> None:
    """A hung ntfy server must not slow ingest: alert() only enqueues."""
    gate = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        gate.wait(2)
        return httpx.Response(200)

    async def main() -> None:
        n = Notifier(NTFY, repo, transport=httpx.MockTransport(slow), snapshot_wait=0.0)
        await n.start()
        t0 = time.monotonic()
        await asyncio.to_thread(n.alert, "inc-1")
        assert time.monotonic() - t0 < 0.5
        gate.set()
        await n.stop()

    asyncio.run(main())


# --- auth and secrets ------------------------------------------------------------------


def test_basic_auth_header_and_password_never_logged(
    repo: Repository, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([503, 401])
    with caplog.at_level(logging.DEBUG):
        run_one(repo, fake)
    expected = base64.b64encode(f"sitewatch-pub:{PASSWORD}".encode()).decode()
    assert fake.requests[0].headers["Authorization"] == f"Basic {expected}"
    assert PASSWORD not in caplog.text and expected not in caplog.text
    assert "push" in caplog.text
    for e in repo.list_audit():
        assert PASSWORD not in str(e)


def test_bearer_token_preferred_and_never_logged(
    repo: Repository, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeNtfy([httpx.ConnectError(f"boom http://x:{TOKEN}@ntfy"), 403])
    settings = replace(NTFY, token=TOKEN)
    with caplog.at_level(logging.DEBUG):
        run_one(repo, fake, settings=settings)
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
            "NTFY_TOPIC": "sitewatch-abc",
            "NTFY_PUBLISHER_TOKEN": TOKEN,
            "NTFY_PUBLISHER_USER": "pub",
            "NTFY_PUBLISHER_PASSWORD": PASSWORD,
            "CONSOLE_PUBLIC_URL": "http://127.0.0.1:8080/",
        }
    )
    assert s.enabled and s.url == "http://ntfy:80" and s.topic == "sitewatch-abc"
    assert s.token == TOKEN and s.user == "pub" and s.password == PASSWORD
    assert s.public_url == "http://127.0.0.1:8080"


@pytest.mark.parametrize(
    "env",
    [
        {"NTFY_URL": "http://ntfy:80"},  # no topic
        {"NTFY_URL": "http://ntfy:80", "NTFY_TOPIC": "t"},  # no credentials
        {"NTFY_URL": "http://ntfy:80", "NTFY_TOPIC": "a/b", "NTFY_PUBLISHER_TOKEN": TOKEN},
    ],
)
def test_incomplete_config_fails_fast(env: dict[str, str]) -> None:
    with pytest.raises(ValueError) as exc:
        NotifySettings.from_env(env).validate()
    assert TOKEN not in str(exc.value)


def test_header_shows_push_state(push_app: Callable[..., FastAPI], client: TestClient) -> None:
    def page(c: TestClient) -> str:
        c.post("/login", data={"user": "op", "password": "correct-horse"})
        return c.get("/").text

    assert "Push: off" in page(client)
    with TestClient(push_app()) as c:
        assert "Push: on" in page(c)


# --- request building and the CLI test push --------------------------------------------


def test_build_request_ascii_headers_and_text_body() -> None:
    msg = PushMessage(title="ALERT · Site é · cam", body="line 1\nline 2 · ü")
    url, headers, content = build_request(NTFY, msg)
    assert url == "http://ntfy:80/sitewatch-test"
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
    assert str(req.url) == "http://127.0.0.1:2586/sitewatch-test"
    assert header_text(req.headers["Title"]) == "SiteWatch test"


def test_cli_push_test_requires_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sitewatch import cli

    for var in ("NTFY_URL", "NTFY_BASE_URL", "NTFY_TOPIC"):
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["push-test"]) == 1
    assert "NTFY_URL" in capsys.readouterr().err


def test_cli_push_test_reports_status_without_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fake: FakeNtfy
) -> None:
    from sitewatch import cli
    from sitewatch.console import notify

    monkeypatch.setenv("NTFY_URL", "http://ntfy:80")
    monkeypatch.setenv("NTFY_BASE_URL", "http://127.0.0.1:2586")
    monkeypatch.setenv("NTFY_TOPIC", "sitewatch-test")
    monkeypatch.setenv("NTFY_PUBLISHER_USER", "pub")
    monkeypatch.setenv("NTFY_PUBLISHER_PASSWORD", PASSWORD)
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
