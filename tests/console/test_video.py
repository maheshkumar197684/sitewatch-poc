import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.settings import ConsoleSettings
from sitewatch.console.video import (
    VIDEO_CONNECT_TIMEOUT_S,
    VIDEO_MAX_STREAMS,
    VIDEO_READ_TIMEOUT_S,
    VideoSlots,
    relay_stream,
)
from sitewatch.contracts import Heartbeat
from tests.conftest import FakeClock
from tests.console.test_operator_api import login

RELAY = "http://relay.test:1984"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"v" * 5000


class Upstream:
    def __init__(self, handler: Any = None) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.handler is not None:
            return self.handler(request)  # type: ignore[no-any-return]
        return httpx.Response(
            200, stream=httpx.ByteStream(MP4), headers={"Content-Type": "video/mp4"}
        )


def make(settings: ConsoleSettings, clock: FakeClock, up: Upstream, relay: str = RELAY) -> FastAPI:
    s = ConsoleSettings(
        data_dir=settings.data_dir,
        sites_file=settings.sites_file,
        session_secret=settings.session_secret,
        operator_user=settings.operator_user,
        operator_password_hash=settings.operator_password_hash,
        video_relay_url=relay,
    )
    return create_app(s, clock, video_transport=httpx.MockTransport(up))


@pytest.fixture
def up() -> Upstream:
    return Upstream()


@pytest.fixture
def vapp(settings: ConsoleSettings, clock: FakeClock, up: Upstream) -> FastAPI:
    return make(settings, clock, up)


@pytest.fixture
def vclient(vapp: FastAPI) -> TestClient:
    c = TestClient(vapp)
    assert login(c).status_code == 303
    return c


def beat(c: TestClient, hdr: Any, site: str = "warehouse-a", cams: Any = None) -> None:
    hb = Heartbeat(
        site_id=site,
        sent_at=c.app.state.clock.now(),  # type: ignore[attr-defined]
        cameras=cams or {"front": "online", "back": "offline"},
        config_version="v1",
        config_error=None,
    )
    r = c.post("/api/v1/ingest/heartbeats", json=hb.model_dump(mode="json"), headers=hdr(site))
    assert r.status_code == 200


def audits(c: TestClient) -> list[dict[str, Any]]:
    return [a for a in c.get("/api/v1/audit").json() if a["action"] == "live_video"]


def test_streams_upstream_bytes(vclient: TestClient, hdr: Any, up: Upstream) -> None:
    beat(vclient, hdr)
    r = vclient.get("/api/v1/video/warehouse-a/front.mp4")
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["cache-control"] == "no-store"
    assert r.content == MP4
    assert [str(q.url) for q in up.requests] == [f"{RELAY}/api/stream.mp4?src=front"]


def test_offline_status_camera_is_still_relayed(vclient: TestClient, hdr: Any) -> None:
    beat(vclient, hdr)
    assert vclient.get("/api/v1/video/warehouse-a/back.mp4").status_code == 200


def test_requires_operator(vapp: FastAPI, hdr: Any, up: Upstream) -> None:
    c = TestClient(vapp)
    beat(c, hdr)
    r = c.get("/api/v1/video/warehouse-a/front.mp4", follow_redirects=False)
    assert r.status_code in (401, 303, 307)
    assert c.get("/api/v1/video/config", follow_redirects=False).status_code in (401, 303, 307)
    assert up.requests == []


def test_camera_of_other_site_is_404(vclient: TestClient, hdr: Any, up: Upstream) -> None:
    beat(vclient, hdr, "warehouse-a", {"front": "online"})
    beat(vclient, hdr, "construction-b", {"gate": "online"})
    assert vclient.get("/api/v1/video/construction-b/front.mp4").status_code == 404
    assert vclient.get("/api/v1/video/nosuch/front.mp4").status_code == 404
    assert vclient.get("/api/v1/video/construction-b/gate.mp4").status_code == 200
    assert len(up.requests) == 1


@pytest.mark.parametrize("cam", ["bad name", "a.b", "x" * 65, "..%2f"])
def test_bad_camera_name_is_404(vclient: TestClient, hdr: Any, up: Upstream, cam: str) -> None:
    beat(vclient, hdr)
    assert vclient.get(f"/api/v1/video/warehouse-a/{cam}.mp4").status_code == 404
    assert up.requests == []


def test_audit_once_per_five_minutes(
    vclient: TestClient, hdr: Any, clock: FakeClock, vapp: FastAPI
) -> None:
    beat(vclient, hdr)
    vclient.get("/api/v1/video/warehouse-a/front.mp4")
    vclient.get("/api/v1/video/warehouse-a/back.mp4")
    rows = audits(vclient)
    assert len(rows) == 1 and rows[0]["detail"] == {"site_id": "warehouse-a"}
    clock.advance(5 * 60 + 1)
    vclient.get("/api/v1/video/warehouse-a/front.mp4")
    assert len(audits(vclient)) == 2


def test_video_audit_is_separate_from_live_view(vclient: TestClient, hdr: Any) -> None:
    beat(vclient, hdr)
    vclient.get("/api/v1/live/warehouse-a/front.jpg")
    vclient.get("/api/v1/video/warehouse-a/front.mp4")
    acts = [a["action"] for a in vclient.get("/api/v1/audit").json()]
    assert acts.count("live_view") == 1 and acts.count("live_video") == 1


def test_audit_failure_is_503_and_no_upstream_call(
    vclient: TestClient, hdr: Any, up: Upstream, vapp: FastAPI
) -> None:
    beat(vclient, hdr)

    def boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("db down")

    vapp.state.repo.add_audit = boom
    assert vclient.get("/api/v1/video/warehouse-a/front.mp4").status_code == 503
    assert up.requests == []
    assert vapp.state.video_slots.in_use == 0


def test_ninth_stream_is_429(vclient: TestClient, hdr: Any, up: Upstream, vapp: FastAPI) -> None:
    beat(vclient, hdr)
    slots: VideoSlots = vapp.state.video_slots
    for _ in range(VIDEO_MAX_STREAMS):
        assert slots.acquire()
    r = vclient.get("/api/v1/video/warehouse-a/front.mp4")
    assert r.status_code == 429
    assert up.requests == []
    assert slots.in_use == VIDEO_MAX_STREAMS
    slots.release()
    assert vclient.get("/api/v1/video/warehouse-a/front.mp4").status_code == 200


def test_slot_released_after_stream_ends(vclient: TestClient, hdr: Any, vapp: FastAPI) -> None:
    beat(vclient, hdr)
    assert vclient.get("/api/v1/video/warehouse-a/front.mp4").status_code == 200
    assert vapp.state.video_slots.in_use == 0


def test_slot_released_after_mid_stream_error(
    settings: ConsoleSettings, clock: FakeClock, hdr: Any
) -> None:
    async def bad_body() -> Any:
        yield b"abc"
        raise httpx.ReadTimeout("stalled")

    up = Upstream(lambda _r: httpx.Response(200, content=bad_body()))
    app = make(settings, clock, up)
    c = TestClient(app)
    assert login(c).status_code == 303
    beat(c, hdr)
    c.get("/api/v1/video/warehouse-a/front.mp4")
    assert app.state.video_slots.in_use == 0


def test_cancelled_stream_closes_upstream_and_releases_slot() -> None:
    async def body() -> Any:
        while True:
            yield b"x" * 100
            await asyncio.sleep(0)

    async def run() -> None:
        slots = VideoSlots(2)
        assert slots.acquire()
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=body()))
        )
        resp = await client.send(client.build_request("GET", "http://x/y"), stream=True)
        gen = relay_stream(resp, slots)
        assert await gen.__anext__()
        await gen.aclose()
        assert slots.in_use == 0
        assert resp.is_closed
        await client.aclose()

    asyncio.run(run())


def test_slots_never_negative() -> None:
    s = VideoSlots(1)
    s.release()
    assert s.in_use == 0
    assert s.acquire() and not s.acquire()


def test_upstream_down_is_502(settings: ConsoleSettings, clock: FakeClock, hdr: Any) -> None:
    def refuse(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused http://user:pw@relay")

    app = make(settings, clock, Upstream(refuse))
    c = TestClient(app)
    assert login(c).status_code == 303
    beat(c, hdr)
    assert c.get("/api/v1/video/warehouse-a/front.mp4").status_code == 502
    assert app.state.video_slots.in_use == 0


def test_upstream_non_200_is_502(settings: ConsoleSettings, clock: FakeClock, hdr: Any) -> None:
    app = make(settings, clock, Upstream(lambda _r: httpx.Response(404, text="no")))
    c = TestClient(app)
    assert login(c).status_code == 303
    beat(c, hdr)
    assert c.get("/api/v1/video/warehouse-a/front.mp4").status_code == 502
    assert app.state.video_slots.in_use == 0


def test_not_configured_is_503(
    settings: ConsoleSettings, clock: FakeClock, hdr: Any, up: Upstream
) -> None:
    app = make(settings, clock, up, relay="")
    c = TestClient(app)
    assert login(c).status_code == 303
    beat(c, hdr)
    assert c.get("/api/v1/video/warehouse-a/front.mp4").status_code == 503
    assert up.requests == []


def test_config_endpoint_reports_enabled(
    vclient: TestClient, settings: ConsoleSettings, clock: FakeClock, up: Upstream
) -> None:
    assert vclient.get("/api/v1/video/config").json() == {"enabled": True}
    c = TestClient(make(settings, clock, up, relay=""))
    assert login(c).status_code == 303
    assert c.get("/api/v1/video/config").json() == {"enabled": False}


def test_constants_and_timeouts() -> None:
    assert VIDEO_MAX_STREAMS == 8
    assert VIDEO_READ_TIMEOUT_S == 15.0
    assert VIDEO_CONNECT_TIMEOUT_S == 3.0


def test_video_paths_are_quiet_in_access_log() -> None:
    import logging

    from sitewatch.console.app import LiveAccessFilter

    rec = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4", "GET", "/api/v1/video/a/b.mp4", "1.1", 200), None,
    )  # fmt: skip
    assert not LiveAccessFilter().filter(rec)
