import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from sitewatch.console.app import create_app
from sitewatch.console.settings import ConsoleSettings
from sitewatch.console.video import (
    VIDEO_CONNECT_TIMEOUT_S,
    VIDEO_MAX_DURATION_S,
    VIDEO_MAX_STREAMS,
    VIDEO_READ_TIMEOUT_S,
    VideoResponse,
    VideoSlots,
    VideoStream,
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
    assert [str(q.url) for q in up.requests] == [f"{RELAY}/api/stream.mp4?src=front&video=h264"]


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


async def _endless_resp() -> tuple[httpx.AsyncClient, httpx.Response]:
    async def body() -> Any:
        while True:
            yield b"x" * 100
            await asyncio.sleep(0)

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=body()))
    )
    resp = await client.send(client.build_request("GET", "http://x/y"), stream=True)
    return client, resp


def test_cancelled_stream_closes_upstream_and_releases_slot() -> None:
    async def run() -> None:
        slots = VideoSlots(2)
        assert slots.acquire()
        client, resp = await _endless_resp()
        gen = VideoStream(resp, slots, lambda: True).chunks()
        assert await gen.__anext__()
        await gen.aclose()
        assert slots.in_use == 0 and resp.is_closed
        await client.aclose()

    asyncio.run(run())


_SCOPE: Any = {"type": "http", "asgi": {"spec_version": "2.4"}, "method": "GET", "headers": []}


def test_disconnect_before_body_starts_releases_slot() -> None:
    """spec 2.4: a failing send on response.start raises ClientDisconnect before the body
    iterator ever starts. A plain StreamingResponse leaks the slot here (in_use 1, not closed)."""

    async def run(plain: bool) -> tuple[int, bool]:
        slots = VideoSlots(2)
        assert slots.acquire()
        client, resp = await _endless_resp()
        st = VideoStream(resp, slots, lambda: True)
        response = StreamingResponse(st.chunks()) if plain else VideoResponse(st)

        async def receive() -> dict[str, Any]:
            return {"type": "http.disconnect"}

        async def send(_m: Any) -> None:
            raise OSError("gone")

        with pytest.raises(ClientDisconnect):
            await response(_SCOPE, receive, send)
        out = (slots.in_use, resp.is_closed)
        await client.aclose()
        return out

    assert asyncio.run(run(False)) == (0, True)
    assert asyncio.run(run(True)) == (1, False)  # documents the leak the subclass fixes


async def _blocked_send(m: Any) -> None:
    if m["type"] == "http.response.start":
        return
    await asyncio.sleep(3600)  # a client that stopped reading


async def _never_disconnects() -> dict[str, Any]:
    await asyncio.sleep(3600)
    return {}


def _blocked_case(valid: Any, **kw: float) -> tuple[float, int, bool]:
    async def run() -> tuple[float, int, bool]:
        slots = VideoSlots(2)
        assert slots.acquire()
        client, resp = await _endless_resp()
        response = VideoResponse(VideoStream(resp, slots, valid), **kw)
        t0 = asyncio.get_running_loop().time()
        await asyncio.wait_for(response(_SCOPE, _never_disconnects, _blocked_send), 5)
        took = asyncio.get_running_loop().time() - t0
        out = (took, slots.in_use, resp.is_closed)
        await client.aclose()
        return out

    return asyncio.run(run())


def test_write_timeout_drops_stalled_client() -> None:
    took, in_use, closed = _blocked_case(
        lambda: True, write_timeout_s=0.3, max_duration_s=60, check_s=60
    )
    assert took < 2 and in_use == 0 and closed


def test_revoked_session_ends_stream_blocked_in_send() -> None:
    valid = [True]
    state = {"n": 0}

    def still_valid() -> bool:
        state["n"] += 1
        return state["n"] < 3  # revoked after the second check

    took, in_use, closed = _blocked_case(
        still_valid, write_timeout_s=60, max_duration_s=60, check_s=0.1
    )
    assert valid[0] and took < 2 and in_use == 0 and closed


def test_duration_cap_ends_stream_blocked_in_send() -> None:
    took, in_use, closed = _blocked_case(
        lambda: True, write_timeout_s=60, max_duration_s=0.3, check_s=60
    )
    assert took < 2 and in_use == 0 and closed


def test_close_is_idempotent_and_double_release_is_an_error() -> None:
    async def run() -> None:
        slots = VideoSlots(2)
        assert slots.acquire()
        client, resp = await _endless_resp()
        st = VideoStream(resp, slots, lambda: True)
        await st.close()
        await st.close()
        assert slots.in_use == 0
        await client.aclose()

    asyncio.run(run())
    with pytest.raises(ValueError):
        VideoSlots(1).release()


class Mono:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        self.t += 1.0  # every look at the clock is one second later
        return self.t


def test_session_invalidated_mid_stream_ends_stream() -> None:
    async def run() -> None:
        slots = VideoSlots(2)
        assert slots.acquire()
        client, resp = await _endless_resp()
        valid = [True]
        st = VideoStream(resp, slots, lambda: valid[0], mono=Mono())
        got = 0
        async for _ in st.chunks():
            got += 1
            if got == 20:
                valid[0] = False
            assert got < 200, "stream must end after the session is revoked"
        assert 20 < got < 60
        assert slots.in_use == 0 and resp.is_closed
        await client.aclose()

    asyncio.run(run())


def test_max_duration_ends_stream() -> None:
    async def run() -> None:
        slots = VideoSlots(2)
        assert slots.acquire()
        client, resp = await _endless_resp()
        st = VideoStream(resp, slots, lambda: True, mono=Mono(), max_duration_s=50.0)
        got = 0
        async for _ in st.chunks():
            got += 1
            assert got < 500
        assert got > 10
        assert slots.in_use == 0 and resp.is_closed
        await client.aclose()

    asyncio.run(run())
    assert VIDEO_MAX_DURATION_S == 600


def test_logout_revokes_running_stream_check(vclient: TestClient, hdr: Any, vapp: FastAPI) -> None:
    beat(vclient, hdr)
    assert vclient.get("/api/v1/video/warehouse-a/front.mp4").status_code == 200
    vclient.post("/logout")
    assert vclient.get("/api/v1/video/warehouse-a/front.mp4").status_code in (401, 303, 307)


def test_upstream_request_is_video_only(vclient: TestClient, hdr: Any, up: Upstream) -> None:
    beat(vclient, hdr)
    vclient.get("/api/v1/video/warehouse-a/front.mp4")
    params = dict(up.requests[0].url.params)
    assert params == {"src": "front", "video": "h264"}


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
