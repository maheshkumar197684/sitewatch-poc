import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.db import Repository
from sitewatch.console.events import EventBus
from sitewatch.console.operator_api import event_stream
from sitewatch.console.settings import ConsoleSettings
from sitewatch.contracts import Heartbeat
from tests.conftest import FakeClock, valid_incident_kwargs
from tests.console.conftest import OPERATOR_PASSWORD, SESSION_SECRET

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 100
REASONS = [
    "insect/spider",
    "animal",
    "weather",
    "lights/shadows",
    "vegetation",
    "authorized person",
    "other",
]


def login(c: TestClient, password: str = OPERATOR_PASSWORD, user: str = "op", **kw: Any) -> Any:
    return c.post("/login", data={"user": user, "password": password}, follow_redirects=False, **kw)


@pytest.fixture
def authed(app: FastAPI) -> TestClient:
    c = TestClient(app)
    assert login(c).status_code == 303
    return c


def hb(site: str, version: str = "v1", error: str | None = None) -> Heartbeat:
    return Heartbeat(
        site_id=site,
        sent_at=datetime(2026, 12, 21, 23, 0, tzinfo=UTC),
        cameras={"front": "online"},
        config_version=version,
        config_error=error,
    )


def inc_body(iid: str, site: str = "warehouse-a", **over: Any) -> dict[str, Any]:
    kw = valid_incident_kwargs(**{"incident_id": iid, "site_id": site, **over})
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}


class Ingest:
    def __init__(self, client: TestClient, hdr: Any) -> None:
        self.client, self.hdr = client, hdr

    def incident(self, iid: str, site: str = "warehouse-a", **over: Any) -> None:
        r = self.client.put(
            f"/api/v1/ingest/incidents/{iid}",
            json=inc_body(iid, site, **over),
            headers=self.hdr(site),
        )
        assert r.status_code == 200, r.text

    def heartbeat(self, site: str, config_version: str = "v1", config_error: str | None = None):
        body = hb(site, config_version, config_error).model_dump(mode="json")
        r = self.client.post("/api/v1/ingest/heartbeats", json=body, headers=self.hdr(site))
        assert r.status_code == 200, r.text

    def media(self, iid: str, kind: str, site: str = "warehouse-a") -> None:
        ctype, data = ("image/jpeg", JPEG) if kind == "snapshot" else ("video/mp4", MP4)
        r = self.client.put(
            f"/api/v1/ingest/incidents/{iid}/{kind}",
            content=data,
            headers={**self.hdr(site), "Content-Type": ctype},
        )
        assert r.status_code == 200, r.text


@pytest.fixture
def ingest(client: TestClient, hdr: Any) -> Ingest:
    return Ingest(client, hdr)


@pytest.fixture
def seeded(ingest: Ingest) -> None:
    ingest.incident("rev-1", verdict="REVIEW", updated_at=datetime(2026, 12, 21, 23, 5, tzinfo=UTC))
    ingest.incident(
        "alert-old", verdict="ALERT", updated_at=datetime(2026, 12, 21, 23, 1, tzinfo=UTC)
    )
    ingest.incident(
        "alert-new", verdict="ALERT", updated_at=datetime(2026, 12, 21, 23, 4, tzinfo=UTC)
    )
    ingest.incident("dis-1", verdict="DISMISSED", reasons=["cat"])


def act(
    c: TestClient,
    action: str,
    iid: str = "alert-new",
    reason: str | None = None,
    seen: str | None = "current",
    **kw: Any,
) -> Any:
    """POST a guard action. ``seen`` is the verdict the guard saw: "current" (default) reads
    it from the API first, as the UI shows it; None omits the field."""
    body: dict[str, Any] = {"action": action}
    if seen == "current":
        r = c.get(f"/api/v1/incidents/{iid}")
        seen = r.json()["verdict"] if r.status_code == 200 else "ALERT"
    if seen is not None:
        body["seen_verdict"] = seen
        body["seen_incident_id"] = kw.pop("seen_iid", iid)
    if reason is not None:
        body["reason"] = reason
    if "note" in kw:
        body["note"] = kw.pop("note")
    return c.post(f"/api/v1/incidents/{iid}/actions", json=body, **kw)


def audit_actions(c: TestClient) -> list[str]:
    return [a["action"] for a in c.get("/api/v1/audit").json()]


# --- auth / login ------------------------------------------------------------


def test_api_requires_login(client: TestClient) -> None:
    assert client.get("/api/v1/incidents").status_code == 401
    for path in ("/api/v1/sites", "/api/v1/audit", "/api/v1/dismissed", "/api/v1/metrics/noise"):
        assert client.get(path).status_code == 401
    assert client.get("/api/v1/stream").status_code == 401
    assert act(client, "acknowledge").status_code == 401


def test_login_sets_hardened_cookie(app: FastAPI) -> None:
    c = TestClient(app)
    r = login(c)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "sitewatch_session=" in cookie and "httponly" in cookie
    assert "samesite=strict" in cookie and "max-age=43200" in cookie and "path=/" in cookie
    assert "secure" not in cookie
    assert c.get("/api/v1/incidents").status_code == 200


def test_cookie_secure_on_https(app: FastAPI) -> None:
    c = TestClient(app, base_url="https://testserver")
    assert "secure" in login(c).headers["set-cookie"].lower()


@pytest.mark.parametrize(
    ("user", "password"), [("op", "bad"), ("nobody", OPERATOR_PASSWORD), ("", "")]
)
def test_login_failures_401(client: TestClient, user: str, password: str) -> None:
    assert login(client, password, user).status_code == 401
    assert client.get("/api/v1/incidents").status_code == 401


def test_login_rate_limited(client: TestClient) -> None:
    for _ in range(5):
        client.post("/login", data={"user": "op", "password": "bad"})
    assert client.post("/login", data={"user": "op", "password": "bad"}).status_code == 429
    # even the right password is refused while limited
    assert login(client).status_code == 429


def test_rate_limit_window_slides(client: TestClient, clock: FakeClock) -> None:
    for _ in range(5):
        login(client, "bad")
    assert login(client, "bad").status_code == 429
    clock.advance(61)
    assert login(client).status_code == 303


def test_failed_attempts_expire_individually(client: TestClient, clock: FakeClock) -> None:
    for _ in range(3):
        login(client, "bad")
    clock.advance(40)
    for _ in range(2):
        login(client, "bad")
    clock.advance(25)  # first three are now >60 s old, two remain
    for _ in range(3):
        assert login(client, "bad").status_code == 401
    assert login(client, "bad").status_code == 429


def test_login_always_runs_password_verify(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    login_mod = __import__("sitewatch.console.session", fromlist=["x"])
    original = login_mod.PasswordHasher.verify

    def spy(self: Any, hash_: str, password: str) -> bool:
        calls.append(hash_)
        return original(self, hash_, password)

    monkeypatch.setattr(login_mod.PasswordHasher, "verify", spy)
    login(client, "whatever", "nobody")  # wrong username
    login(client, "whatever", "op")  # wrong password
    assert len(calls) == 2


def test_logout_clears_session(authed: TestClient) -> None:
    r = authed.post("/logout", follow_redirects=False)
    assert r.status_code == 303
    assert authed.get("/api/v1/incidents").status_code == 401


def test_session_expires_after_12h(authed: TestClient, clock: FakeClock) -> None:
    clock.advance(12 * 3600 - 1)
    assert authed.get("/api/v1/incidents").status_code == 200
    clock.advance(2)
    assert authed.get("/api/v1/incidents").status_code == 401


def test_tampered_cookie_rejected(authed: TestClient) -> None:
    value = authed.cookies["sitewatch_session"]
    authed.cookies.clear()
    authed.cookies.set("sitewatch_session", value[:-2] + ("AA" if value[-2:] != "AA" else "BB"))
    assert authed.get("/api/v1/incidents").status_code == 401
    authed.cookies.set("sitewatch_session", "garbage", domain="testserver.local")
    assert authed.get("/api/v1/incidents").status_code == 401


def test_cookie_signed_with_other_secret_rejected(
    settings: ConsoleSettings, clock: FakeClock, tmp_path: Path
) -> None:
    other = create_app(
        replace(settings, session_secret="y" * 40, data_dir=tmp_path / "other"), clock
    )
    c1, c2 = TestClient(other), TestClient(other)
    login(c1)
    forged = c1.cookies["sitewatch_session"]
    app = create_app(settings, clock)
    c2 = TestClient(app)
    c2.cookies.set("sitewatch_session", forged)
    assert c2.get("/api/v1/incidents").status_code == 401


@pytest.mark.parametrize("secret", ["", "short", "x" * 31])
def test_missing_or_short_secret_fails_startup(
    settings: ConsoleSettings, clock: FakeClock, secret: str
) -> None:
    with pytest.raises(ValueError, match="SESSION_SECRET"):
        create_app(replace(settings, session_secret=secret), clock)


def test_secret_of_32_chars_ok(settings: ConsoleSettings, clock: FakeClock) -> None:
    assert create_app(replace(settings, session_secret="x" * 32), clock) is not None
    assert len(SESSION_SECRET) >= 32


# --- queue -------------------------------------------------------------------


def test_queue_orders_alert_before_review(authed: TestClient, seeded: None) -> None:
    rows = authed.get("/api/v1/incidents?status=open").json()
    assert [i["verdict"] for i in rows] == ["ALERT", "ALERT", "REVIEW"]
    assert [i["incident_id"] for i in rows] == ["alert-new", "alert-old", "rev-1"]


def test_queue_filters(authed: TestClient, seeded: None) -> None:
    ids = lambda q: [i["incident_id"] for i in authed.get(f"/api/v1/incidents{q}").json()]  # noqa: E731
    assert ids("?verdict=REVIEW") == ["rev-1"]
    assert ids("?verdict=ALERT,REVIEW&limit=2") == ["alert-new", "alert-old"]
    assert ids("?site_id=retail-c") == []
    assert ids("?since=2026-12-21T23:03:00%2B00:00&status=open") == ["alert-new", "rev-1"]
    assert "dis-1" not in ids("?status=open")


def test_queue_offset_pages_without_gaps(authed: TestClient, seeded: None) -> None:
    pages = [
        [i["incident_id"] for i in authed.get(f"/api/v1/incidents?limit=2&offset={o}").json()]
        for o in (0, 2, 4)
    ]
    assert [len(p) for p in pages] == [2, 2, 0]
    assert sorted(pages[0] + pages[1]) == ["alert-new", "alert-old", "dis-1", "rev-1"]
    assert authed.get("/api/v1/incidents?offset=-1").status_code == 422


@pytest.mark.parametrize(
    "q", ["verdict=BOGUS", "verdict=ALERT,NOPE", "status=weird", "limit=0", "limit=501"]
)
def test_queue_validation(authed: TestClient, q: str) -> None:
    assert authed.get(f"/api/v1/incidents?{q}").status_code == 422


def test_incident_json_shape(authed: TestClient, seeded: None, ingest: Ingest) -> None:
    ingest.media("alert-new", "snapshot")
    j = authed.get("/api/v1/incidents/alert-new").json()
    expected = {
        "incident_id", "site_id", "camera", "seq", "verdict", "priority", "labels", "top_score",
        "rule_ids", "reasons", "frigate_event_ids", "started_at", "updated_at", "ended_at",
        "condition_met_at", "received_at", "first_alert_received_at", "demo_time", "status",
        "description", "clock_skew", "has_snapshot", "has_clip",
        "first_received_at", "handled_at", "archived_at", "local_day", "archived",
    }  # fmt: skip
    assert set(j) == expected
    assert j["labels"] == ["person"] and j["has_snapshot"] is True and j["has_clip"] is False
    assert j["status"] == "open" and j["first_alert_received_at"].endswith("+00:00")
    assert datetime.fromisoformat(j["started_at"]).utcoffset() == timedelta(0)
    assert authed.get("/api/v1/incidents/missing").status_code == 404
    assert authed.get("/api/v1/incidents/CON").status_code == 422


# --- media ---------------------------------------------------------------------


def test_media_routes(authed: TestClient, seeded: None, ingest: Ingest) -> None:
    ingest.media("alert-new", "snapshot")
    ingest.media("alert-new", "clip")
    for kind, ctype, data in (("snapshot", "image/jpeg", JPEG), ("clip", "video/mp4", MP4)):
        r = authed.get(f"/api/v1/incidents/alert-new/{kind}")
        assert r.status_code == 200 and r.content == data
        assert r.headers["content-type"] == ctype
        assert r.headers["cache-control"] == "private, no-store"
        assert r.headers["x-content-type-options"] == "nosniff"


def test_media_missing_404_and_validation(authed: TestClient, seeded: None) -> None:
    assert authed.get("/api/v1/incidents/alert-new/snapshot").status_code == 404
    assert authed.get("/api/v1/incidents/nope/clip").status_code == 404
    assert authed.get("/api/v1/incidents/CON/clip").status_code == 422


def test_media_requires_login(client: TestClient) -> None:
    assert client.get("/api/v1/incidents/x/snapshot").status_code == 401


# --- actions -------------------------------------------------------------------


def test_false_alarm_requires_reason_and_is_audited(authed: TestClient, seeded: None) -> None:
    assert act(authed, "false_alarm").status_code == 422
    assert act(authed, "false_alarm", reason="dragon").status_code == 422
    assert act(authed, "false_alarm", reason="insect/spider").status_code == 200
    audit = authed.get("/api/v1/audit").json()
    assert audit[0]["action"] == "false_alarm" and audit[0]["actor"] == "op"
    assert audit[0]["incident_id"] == "alert-new"
    assert audit[0]["detail"]["reason"] == "insect/spider"
    assert audit[0]["detail"]["previous_status"] == "open"


@pytest.mark.parametrize("reason", REASONS)
def test_every_listed_reason_accepted(authed: TestClient, seeded: None, reason: str) -> None:
    assert act(authed, "false_alarm", reason=reason).status_code == 200


@pytest.mark.parametrize(
    ("action", "status"),
    [("acknowledge", "acknowledged"), ("escalate", "escalated"), ("false_alarm", "false_alarm")],
)
def test_action_status_mapping(authed: TestClient, seeded: None, action: str, status: str) -> None:
    r = act(authed, action, reason="other" if action == "false_alarm" else None)
    assert r.status_code == 200 and r.json()["status"] == status
    assert authed.get("/api/v1/incidents/alert-new").json()["status"] == status


def test_reason_ignored_for_non_false_alarm(authed: TestClient, seeded: None) -> None:
    assert act(authed, "acknowledge", reason="dragon").status_code == 200
    assert authed.get("/api/v1/audit").json()[0]["detail"]["reason"] is None


def test_note_limits_and_sanitising(authed: TestClient, seeded: None) -> None:
    assert act(authed, "acknowledge", note="x" * 501).status_code == 422
    assert act(authed, "acknowledge", note="x" * 500).status_code == 200
    assert act(authed, "escalate", note="a\x00b\x07c\r\nd\te<b>").status_code == 200
    assert authed.get("/api/v1/audit").json()[0]["detail"]["note"] == "abc\nde<b>"


def test_note_unicode_line_breaks_become_newlines(authed: TestClient, seeded: None) -> None:
    # U+2028 and U+2029 are line breaks too: normalized to \n like a typed newline; the other
    # vertical controls (\v \f \x1c-\x1e \x85) are stripped as control characters.
    note = "a\u2028b\u2029c\vd\fe\x1cf\x1dg\x1eh\x85i"
    assert act(authed, "escalate", note=note).status_code == 200
    assert authed.get("/api/v1/audit").json()[0]["detail"]["note"] == "a\nb\ncdefghi"


def test_unknown_action_and_incident(authed: TestClient, seeded: None) -> None:
    assert act(authed, "delete").status_code == 422
    assert act(authed, "acknowledge", iid="nope").status_code == 404
    assert act(authed, "acknowledge", iid="CON").status_code == 422


def test_action_on_auto_closed_is_409(authed: TestClient, seeded: None) -> None:
    assert act(authed, "acknowledge", iid="dis-1").status_code == 409
    assert authed.get("/api/v1/incidents/dis-1").json()["status"] == "auto_closed"
    assert "acknowledge" not in audit_actions(authed)


def test_action_publishes_events(app: FastAPI, ingest: Ingest, seeded: None) -> None:
    with TestClient(app) as c:
        assert login(c).status_code == 303
        sub = app.state.bus.subscribe()

        async def two() -> list[Any]:
            return [await asyncio.wait_for(sub.__anext__(), 2) for _ in range(2)]

        assert act(c, "acknowledge").status_code == 200
        kinds = sorted(e.kind for e in c.portal.call(two))  # type: ignore[union-attr]
        assert kinds == ["audit", "incident"]
        sub.close()


def test_post_with_foreign_origin_rejected(authed: TestClient, seeded: None) -> None:
    r = act(authed, "acknowledge", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert authed.get("/api/v1/incidents/alert-new").json()["status"] == "open"


def test_csrf_origin_rules(authed: TestClient, seeded: None, app: FastAPI) -> None:
    assert act(authed, "acknowledge", headers={"Origin": "http://testserver"}).status_code == 200
    assert act(authed, "acknowledge", headers={"Origin": "null"}).status_code == 403
    assert act(authed, "acknowledge", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert act(authed, "acknowledge", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert act(authed, "acknowledge").status_code == 200  # absent Origin allowed
    other = TestClient(app)
    r = other.post(
        "/login",
        data={"user": "op", "password": OPERATOR_PASSWORD},
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert r.status_code == 403
    r = authed.post("/logout", headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403


# --- audit -----------------------------------------------------------------------


def test_incident_created_and_verdict_raised_audited(
    authed: TestClient, ingest: Ingest, clock: FakeClock
) -> None:
    ingest.incident("i1", verdict="REVIEW", seq=1)
    clock.advance(5)
    ingest.incident("i1", verdict="ALERT", seq=2)
    ingest.incident("i1", verdict="ALERT", seq=3)  # no new raise
    rows = authed.get("/api/v1/audit").json()
    assert [r["action"] for r in rows] == ["verdict raised", "incident created"]
    assert rows[0]["actor"] == "system:warehouse-a" and rows[0]["incident_id"] == "i1"
    assert rows[0]["detail"] == {"from": "REVIEW", "to": "ALERT"}


def test_stale_upsert_not_audited(authed: TestClient, ingest: Ingest) -> None:
    ingest.incident("i1", seq=2)
    ingest.incident("i1", seq=1, verdict="ALERT")
    assert audit_actions(authed) == ["incident created"]


def test_config_change_creates_audit_entry(authed: TestClient, ingest: Ingest) -> None:
    ingest.heartbeat("retail-c", config_version="aaa")
    ingest.heartbeat("retail-c", config_version="bbb")
    rows = authed.get("/api/v1/audit").json()
    assert any(a["action"] == "rules updated" for a in rows)
    top = rows[0]
    assert top["actor"] == "system:retail-c" and top["detail"] == {"from": "aaa", "to": "bbb"}


def test_unchanged_heartbeat_not_audited(authed: TestClient, ingest: Ingest) -> None:
    ingest.heartbeat("retail-c", config_version="aaa")
    ingest.heartbeat("retail-c", config_version="aaa")
    assert authed.get("/api/v1/audit").json() == []


def test_config_error_set_changed_cleared(authed: TestClient, ingest: Ingest) -> None:
    ingest.heartbeat("retail-c")
    ingest.heartbeat("retail-c", config_error="bad yaml")
    ingest.heartbeat("retail-c", config_error="bad yaml")
    ingest.heartbeat("retail-c", config_error="worse")
    ingest.heartbeat("retail-c", config_error=None)
    assert audit_actions(authed) == ["config error cleared", "config error", "config error"]


def test_audit_newest_first_limit_since(
    authed: TestClient, ingest: Ingest, clock: FakeClock
) -> None:
    ingest.incident("i1")
    clock.advance(100)
    ingest.incident("i2")
    rows = authed.get("/api/v1/audit").json()
    assert [r["incident_id"] for r in rows] == ["i2", "i1"]
    assert len(authed.get("/api/v1/audit?limit=1").json()) == 1
    since = (clock.now() - timedelta(seconds=50)).isoformat().replace("+", "%2B")
    assert [r["incident_id"] for r in authed.get(f"/api/v1/audit?since={since}").json()] == ["i2"]
    assert authed.get("/api/v1/audit?limit=0").status_code == 422


def test_ingest_responses_unchanged(ingest: Ingest, client: TestClient, hdr: Any) -> None:
    r = client.put("/api/v1/ingest/incidents/i9", json=inc_body("i9"), headers=hdr("warehouse-a"))
    assert r.json() == {"applied": True}
    r = client.post(
        "/api/v1/ingest/heartbeats",
        json=hb("retail-c").model_dump(mode="json"),
        headers=hdr("retail-c"),
    )
    assert r.json() == {"ok": True}


def test_ingest_applied_upsert_publishes_incident_event(
    app: FastAPI, ingest: Ingest, hdr: Any
) -> None:
    with TestClient(app) as c:
        sub = app.state.bus.subscribe()
        r = c.put(
            "/api/v1/ingest/incidents/evt-1", json=inc_body("evt-1"), headers=hdr("warehouse-a")
        )
        assert r.json() == {"applied": True}

        async def first_incident() -> Any:
            while True:
                ev = await asyncio.wait_for(sub.__anext__(), 2)
                if ev.kind == "incident":
                    return ev

        ev = c.portal.call(first_incident)  # type: ignore[union-attr]
        assert ev.data["incident_id"] == "evt-1" and ev.data["verdict"] == "ALERT"
        sub.close()


# --- sites / metrics / dismissed --------------------------------------------------


def site(c: TestClient, sid: str) -> dict[str, Any]:
    return next(s for s in c.get("/api/v1/sites").json() if s["site_id"] == sid)


def test_site_offline_after_90s(authed: TestClient, repo: Repository, clock: FakeClock) -> None:
    repo.record_heartbeat(hb("retail-c"), clock.now())
    assert site(authed, "retail-c")["online"] is True
    clock.advance(90)
    assert site(authed, "retail-c")["online"] is True
    clock.advance(1)
    assert site(authed, "retail-c")["online"] is False


def test_sites_listing_fields(authed: TestClient, ingest: Ingest, seeded: None) -> None:
    ingest.heartbeat("warehouse-a", config_version="v7", config_error="oops")
    s = site(authed, "warehouse-a")
    assert s["cameras"] == {"front": "online"} and s["config_version"] == "v7"
    assert s["config_error"] == "oops" and s["open_incidents"] == 3
    never = site(authed, "construction-b")
    assert never["online"] is False and never["open_incidents"] == 0
    assert "key_hash" not in s
    assert act(authed, "acknowledge").status_code == 200
    assert site(authed, "warehouse-a")["open_incidents"] == 2


def test_noise_metrics_defaults_to_last_12h(
    authed: TestClient, ingest: Ingest, clock: FakeClock, hdr: Any, client: TestClient
) -> None:
    ingest.incident("recent", started_at=clock.now() - timedelta(hours=1))
    ingest.incident("old", started_at=clock.now() - timedelta(hours=20), seq=1)
    j = authed.get("/api/v1/metrics/noise").json()
    assert j["alerts"] == 1 and "by_site" in j
    since = (clock.now() - timedelta(hours=30)).isoformat().replace("+", "%2B")
    assert authed.get(f"/api/v1/metrics/noise?since={since}").json()["alerts"] == 2
    assert authed.get("/api/v1/metrics/noise?site_id=retail-c").json()["alerts"] == 0


def test_dismissed_listing(authed: TestClient, seeded: None, ingest: Ingest) -> None:
    ingest.incident("dis-2", verdict="DISMISSED", reasons=["wind"],
                    updated_at=datetime(2026, 12, 21, 23, 30, tzinfo=UTC))  # fmt: skip
    rows = authed.get("/api/v1/dismissed").json()
    assert [r["incident_id"] for r in rows] == ["dis-2", "dis-1"]
    assert rows[0]["reasons"] == ["wind"]
    assert authed.get("/api/v1/dismissed?site_id=retail-c").json() == []
    assert authed.get("/api/v1/dismissed?limit=501").status_code == 422


# --- SSE ---------------------------------------------------------------------------


def test_event_stream_yields_and_unsubscribes() -> None:
    async def run() -> None:
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        gen = event_stream(bus, lambda: True)
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0)
        assert len(bus._subs) == 1  # pyright: ignore[reportPrivateUsage]
        bus.publish("incident", {"incident_id": "x"})
        item = await asyncio.wait_for(task, 2)
        assert item == {"event": "incident", "data": '{"incident_id": "x"}'}
        await gen.aclose()
        assert bus._subs == []  # pyright: ignore[reportPrivateUsage]

    asyncio.run(run())


def test_event_stream_cancel_closes_subscription() -> None:
    async def run() -> None:
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        task = asyncio.ensure_future(event_stream(bus, lambda: True).__anext__())
        await asyncio.sleep(0)
        assert len(bus._subs) == 1  # pyright: ignore[reportPrivateUsage]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert bus._subs == []  # pyright: ignore[reportPrivateUsage]

    asyncio.run(run())


# --- fix round 1 ---------------------------------------------------------------------


def _status(c: TestClient, iid: str) -> str:
    return c.get(f"/api/v1/incidents/{iid}").json()["status"]


@pytest.mark.parametrize(
    ("action", "reason", "expected"),
    [
        ("false_alarm", "animal", "open"),
        ("acknowledge", None, "open"),
        ("escalate", None, "escalated"),
    ],
)
def test_verdict_raise_reopens_actioned_incident(
    authed: TestClient, ingest: Ingest, action: str, reason: str | None, expected: str
) -> None:
    ingest.incident("r1", verdict="REVIEW", seq=1)
    assert act(authed, action, iid="r1", reason=reason).status_code == 200
    ingest.incident("r1", verdict="ALERT", seq=2)
    assert _status(authed, "r1") == expected
    queue = [i["incident_id"] for i in authed.get("/api/v1/incidents?status=open").json()]
    assert ("r1" in queue) is (expected == "open")
    reopened = [a for a in authed.get("/api/v1/audit").json() if a["action"] == "incident reopened"]
    if expected == "open":
        assert reopened[0]["actor"] == "system:warehouse-a"
        assert reopened[0]["detail"] == {
            "previous_status": "acknowledged" if action == "acknowledge" else "false_alarm",
            "old_verdict": "REVIEW",
            "new_verdict": "ALERT",
        }
    else:
        assert reopened == []


def test_same_verdict_update_does_not_reopen(authed: TestClient, ingest: Ingest) -> None:
    ingest.incident("r2", verdict="ALERT", seq=1)
    assert act(authed, "acknowledge", iid="r2").status_code == 200
    ingest.incident("r2", verdict="ALERT", seq=2)
    assert _status(authed, "r2") == "acknowledged"
    assert "incident reopened" not in audit_actions(authed)


def test_guard_action_audit_includes_verdict(authed: TestClient, seeded: None) -> None:
    assert act(authed, "acknowledge").status_code == 200
    assert authed.get("/api/v1/audit").json()[0]["detail"]["verdict"] == "ALERT"


def test_limiter_reserves_atomically_and_caps_inflight(clock: FakeClock) -> None:
    from sitewatch.console.session import LoginRateLimiter

    lim = LoginRateLimiter(clock)
    assert lim.try_acquire("ip") and lim.try_acquire("ip")
    assert lim.try_acquire("ip") is False  # in-flight cap 2
    assert lim.try_acquire("other") is True
    lim.record_failure("ip")
    lim.record_failure("ip")
    for _ in range(3):
        assert lim.try_acquire("ip")
        lim.record_failure("ip")
    assert lim.try_acquire("ip") is False  # 5 failures in window
    lim.release("other")


def test_parallel_wrong_logins_are_limited(app: FastAPI) -> None:
    import threading

    checked: list[int] = []
    real = app.state.credentials.check

    def slow(user: str, password: str) -> bool:
        import time

        checked.append(1)
        time.sleep(0.2)
        return real(user, password)

    app.state.credentials.check = slow
    client = TestClient(app)
    codes: list[int] = []

    def go() -> None:
        codes.append(login(client, "bad").status_code)

    threads = [threading.Thread(target=go) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(checked) <= 5
    assert codes.count(429) >= 5 and len(codes) == 10


def test_successful_login_releases_reservation(client: TestClient) -> None:
    for _ in range(4):
        assert login(client).status_code == 303  # successes never accumulate
    assert login(client).status_code == 303


def test_token_unusable_after_logout(authed: TestClient, app: FastAPI) -> None:
    token = authed.cookies["sitewatch_session"]
    assert authed.post("/logout", follow_redirects=False).status_code == 303
    other = TestClient(app)
    other.cookies.set("sitewatch_session", token)
    assert other.get("/api/v1/incidents").status_code == 401


def test_session_store_is_bounded(clock: FakeClock) -> None:
    from sitewatch.console.session import SessionManager

    sm = SessionManager("s" * 40, clock, max_sessions=3)
    tokens = [sm.issue("op") for _ in range(5)]
    assert [sm.verify(t) for t in tokens] == [None, None, "op", "op", "op"]


def test_event_stream_ends_when_session_revoked_or_expired(clock: FakeClock) -> None:
    from sitewatch.console.session import SessionManager

    async def run() -> None:
        for kill in ("revoke", "expire"):
            sm = SessionManager("s" * 40, clock)
            token = sm.issue("op")
            bus = EventBus()
            bus.bind_loop(asyncio.get_running_loop())
            gen = event_stream(bus, lambda sm=sm, token=token: sm.verify(token) == "op", tick=0.05)
            task = asyncio.ensure_future(gen.__anext__())
            await asyncio.sleep(0.01)
            bus.publish("incident", {"n": 1})
            assert (await asyncio.wait_for(task, 2))["event"] == "incident"
            task = asyncio.ensure_future(gen.__anext__())
            if kill == "revoke":
                sm.revoke(token)
            else:
                clock.advance(12 * 3600 + 1)
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(task, 2)
            assert bus._subs == []  # pyright: ignore[reportPrivateUsage]

    asyncio.run(run())


# --- R47: an action never lands on a verdict the guard did not see -------------------


@pytest.mark.parametrize(
    ("action", "reason"),
    [("false_alarm", "animal"), ("acknowledge", None), ("escalate", None)],
)
def test_action_on_raised_verdict_is_409_and_stays_in_queue(
    authed: TestClient, ingest: Ingest, action: str, reason: str | None
) -> None:
    ingest.incident("race", verdict="REVIEW", seq=1)
    # the guard opens the form on REVIEW; meanwhile the site raises it to ALERT
    ingest.incident("race", verdict="ALERT", seq=2)
    r = act(authed, action, iid="race", reason=reason, seen="REVIEW")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "verdict_changed" and detail["verdict"] == "ALERT"
    assert detail["message"] == "Verdict changed to ALERT — review again."
    assert _status(authed, "race") == "open"
    queue = [i["incident_id"] for i in authed.get("/api/v1/incidents?status=open").json()]
    assert "race" in queue
    refused = authed.get("/api/v1/audit").json()[0]
    assert refused["action"] == "action refused: verdict changed"
    assert refused["actor"] == "op" and refused["incident_id"] == "race"
    assert refused["detail"] == {
        "attempted": action,
        "seen_verdict": "REVIEW",
        "verdict": "ALERT",
        "status": "open",
    }
    assert action not in audit_actions(authed)


def test_action_after_review_again_proceeds(authed: TestClient, ingest: Ingest) -> None:
    ingest.incident("race", verdict="REVIEW", seq=1)
    ingest.incident("race", verdict="ALERT", seq=2)
    assert act(authed, "false_alarm", iid="race", reason="animal", seen="REVIEW").status_code == 409
    r = act(authed, "false_alarm", iid="race", reason="animal", seen="ALERT")
    assert r.status_code == 200 and r.json()["status"] == "false_alarm"


@pytest.mark.parametrize("seen", ["ALERT", "REVIEW"])
def test_action_on_unchanged_or_lower_verdict_proceeds(
    authed: TestClient, ingest: Ingest, seen: str
) -> None:
    ingest.incident("same", verdict="REVIEW", seq=1)
    assert act(authed, "acknowledge", iid="same", seen=seen).status_code == 200
    assert _status(authed, "same") == "acknowledged"


def test_action_without_seen_verdict_is_422(authed: TestClient, seeded: None) -> None:
    assert act(authed, "acknowledge", seen=None).status_code == 422
    assert act(authed, "acknowledge", seen="PANIC").status_code == 422
    assert _status(authed, "alert-new") == "open"
    assert "acknowledge" not in audit_actions(authed)


def test_action_verdict_must_belong_to_the_url_incident(authed: TestClient, ingest: Ingest) -> None:
    """A verdict seen on another incident (here a higher ALERT) cannot pass the R47 gate for
    an incident the guard never looked at."""
    ingest.incident("seen-a", verdict="ALERT", seq=1)
    ingest.incident("other-b", verdict="REVIEW", seq=1)
    ingest.incident("other-b", verdict="ALERT", seq=2)
    r = act(authed, "false_alarm", iid="other-b", reason="animal", seen="ALERT", seen_iid="seen-a")
    assert r.status_code == 422
    assert r.json()["detail"] == "seen_incident_id does not match the incident in the URL"
    assert _status(authed, "other-b") == "open"
    assert "false_alarm" not in audit_actions(authed)
    body = {"action": "acknowledge", "seen_verdict": "ALERT"}  # id missing
    assert authed.post("/api/v1/incidents/other-b/actions", json=body).status_code == 422
    assert _status(authed, "other-b") == "open"
