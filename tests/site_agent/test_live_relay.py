"""LiveRelay: pacing, failure throttling, keys, hot reload; FrigateMedia.latest_frame."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import httpx
import pytest

from sitewatch.site_agent.config import SiteConfig
from sitewatch.site_agent.frigate_api import FrigateMedia
from sitewatch.site_agent.live_relay import LiveRelay
from tests.conftest import FakeClock

JPEG = b"\xff\xd8\xff\xe0frame"
START = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def site(*cameras: str) -> SiteConfig:
    # Only `cameras[].name` is read by the relay.
    return cast(SiteConfig, SimpleNamespace(cameras=[SimpleNamespace(name=c) for c in cameras]))


class Console:
    def __init__(self) -> None:
        self.puts: list[httpx.Request] = []
        self.demand_gets: list[httpx.Request] = []
        self.watching: dict[str, bool] = {}
        self.fail: Callable[[httpx.Request], httpx.Response] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail is not None:
            return self.fail(request)
        key = request.headers["X-Site-Key"]
        watching = self.watching.get(key, False)
        if request.method == "PUT":
            self.puts.append(request)
        else:
            self.demand_gets.append(request)
        return httpx.Response(200, json={"watching": watching})


def make(
    console: Console,
    sites: dict[str, SiteConfig] | None = None,
    keys: dict[str, str] | None = None,
    frames: Callable[[str], bytes | None] | None = None,
) -> tuple[LiveRelay, FakeClock, dict[str, SiteConfig]]:
    clock = FakeClock(START)
    current = sites if sites is not None else {"a": site("c1", "c2"), "b": site("d1")}
    relay = LiveRelay(
        lambda: current,
        keys if keys is not None else {"a": "ka", "b": "kb"},
        "http://central:8080/",
        frames or (lambda _c: JPEG),
        httpx.Client(transport=httpx.MockTransport(console)),
        clock,
    )
    return relay, clock, current


def test_idle_pace() -> None:
    console = Console()
    relay, clock, _ = make(console)
    relay.run_once()
    assert len(console.puts) == 3
    for _ in range(25):  # 12.5 s in 0.5 s steps
        clock.advance(0.5)
        relay.run_once()
    assert len(console.puts) == 3
    assert 2 * 5 <= len(console.demand_gets) <= 2 * 6  # at most once per 2 s per site
    clock.advance(30)
    relay.run_once()
    assert len(console.puts) == 6


def test_fast_pace_when_watching() -> None:
    console = Console()
    console.watching = {"ka": True}
    relay, clock, _ = make(console)
    relay.run_once()
    assert len(console.puts) == 3
    clock.advance(2)
    relay.run_once()
    assert len(console.puts) == 3 + 2 + 0  # site a again (2 cameras); b is idle
    clock.advance(2)
    relay.run_once()
    assert len(console.puts) == 7


def test_failures_skipped_and_throttled(caplog: pytest.LogCaptureFixture) -> None:
    console = Console()
    relay, clock, _ = make(console, frames=lambda _c: None)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            relay.run_once()
            clock.advance(31)
    assert console.puts == []
    assert 2 <= len(caplog.records) <= 6  # per site, once per minute: 155 s -> 3 each at most

    caplog.clear()
    calls: list[str] = []

    def boom(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if len(calls) % 2:
            raise httpx.ConnectError("down")
        return httpx.Response(500)

    console.fail = boom
    relay, clock, _ = make(console)
    console.fail = boom
    with caplog.at_level(logging.WARNING):
        relay.run_once()  # a: connect error on first camera, pass stops; b: 500
        clock.advance(30)
        relay.run_once()
    assert len(calls) == 4  # no retries within a pass
    assert (
        len([r for r in caplog.records if r.name.endswith("live_relay")]) == 2
    )  # one per site; second pass is within 60 s
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        for _ in range(10):
            clock.advance(0.5)
            relay.run_once()
    assert caplog.records == []


def test_warnings_at_most_once_a_minute_per_site(caplog: pytest.LogCaptureFixture) -> None:
    console = Console()

    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    console.fail = down
    relay, clock, _ = make(console, sites={"a": site("c1")}, keys={"a": "ka"})
    with caplog.at_level(logging.WARNING):
        for _ in range(4):  # 30 s apart: t = 0, 30, 60, 90
            relay.run_once()
            clock.advance(30)
    assert len(caplog.records) == 2  # t=0 and t=60
    assert "ka" not in caplog.text


def test_site_without_key_skipped() -> None:
    console = Console()
    relay, _, _ = make(console, keys={"b": "kb"})
    relay.run_once()
    assert [r.url.path for r in console.puts] == ["/api/v1/ingest/live/d1"]


def test_uses_site_key_header_and_paths() -> None:
    console = Console()
    relay, _, _ = make(console)
    relay.run_once()
    got = {(r.url.path, r.headers["X-Site-Key"]) for r in console.puts}
    assert got == {
        ("/api/v1/ingest/live/c1", "ka"),
        ("/api/v1/ingest/live/c2", "ka"),
        ("/api/v1/ingest/live/d1", "kb"),
    }
    assert all(
        r.headers["Content-Type"] == "image/jpeg" and r.content == JPEG for r in console.puts
    )
    assert all(str(r.url).startswith("http://central:8080/api/") for r in console.puts)


def test_demand_poll_uses_key() -> None:
    console = Console()
    relay, clock, _ = make(console)
    relay.run_once()
    clock.advance(2)
    relay.run_once()
    assert {r.headers["X-Site-Key"] for r in console.demand_gets} == {"ka", "kb"}
    assert {r.url.path for r in console.demand_gets} == {"/api/v1/ingest/live/demand"}


def test_viewer_arriving_via_demand_poll_speeds_up() -> None:
    console = Console()
    relay, clock, _ = make(console, sites={"a": site("c1")}, keys={"a": "ka"})
    relay.run_once()
    console.watching = {"ka": True}
    clock.advance(2)
    relay.run_once()  # demand poll flips to watching
    clock.advance(2)
    relay.run_once()
    assert len(console.puts) == 2


def test_hot_reloaded_cameras() -> None:
    console = Console()
    relay, clock, current = make(console, sites={"a": site("c1")}, keys={"a": "ka"})
    relay.run_once()
    current["a"] = site("c1", "c9")
    clock.advance(30)
    relay.run_once()
    assert [r.url.path[-2:] for r in console.puts] == ["c1", "c1", "c9"]


def test_frames_callable_exception_does_not_escape() -> None:
    def bad(_c: str) -> bytes | None:
        raise RuntimeError("x")

    relay, _, _ = make(Console(), frames=bad)
    relay.run_once()


def frigate(handler: Callable[[httpx.Request], httpx.Response]) -> FrigateMedia:
    return FrigateMedia("http://frigate:5000", httpx.Client(transport=httpx.MockTransport(handler)))


def test_latest_frame_validation() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/notjpeg/latest.jpg"):
            return httpx.Response(200, content=b"<html>")
        return httpx.Response(200, content=JPEG)

    media = frigate(handler)
    assert media.latest_frame("../etc") is None
    assert media.latest_frame("a b") is None
    assert seen == []
    assert media.latest_frame("notjpeg") is None
    assert media.latest_frame("con_yard") == JPEG
    assert str(seen[-1].url) == "http://frigate:5000/api/con_yard/latest.jpg?h=360"


def test_latest_frame_errors_return_none() -> None:
    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert frigate(down).latest_frame("cam") is None
    assert frigate(lambda _r: httpx.Response(404)).latest_frame("cam") is None


def test_stop_during_a_request_logs_no_exception(caplog: pytest.LogCaptureFixture) -> None:
    import threading

    stop = threading.Event()

    def closing(_r: httpx.Request) -> httpx.Response:
        stop.set()  # shutdown begins while the request is in flight
        raise RuntimeError("Cannot send a request, as the client has been closed.")

    console = Console()
    console.fail = closing
    relay, _, _ = make(console, sites={"a": site("c1")}, keys={"a": "ka"})
    with caplog.at_level(logging.DEBUG):
        relay.run(stop)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert not any(r.exc_info for r in caplog.records)


def test_watched_site_with_no_frames_drops_back_to_idle() -> None:
    console = Console()
    console.watching = {"ka": True}
    got: list[bytes | None] = [JPEG]
    relay, clock, _ = make(
        console, sites={"a": site("c1")}, keys={"a": "ka"}, frames=lambda _c: got[0]
    )
    relay.run_once()  # a picture goes out and the reply says someone is watching
    assert len(console.puts) == 1
    got[0] = None  # Frigate now returns nothing
    console.watching = {"ka": True}
    clock.advance(2)
    relay.run_once()  # fast pass sends nothing: the relay must ask the console instead
    assert len(console.puts) == 1 and len(console.demand_gets) == 1
    console.watching = {"ka": False}  # the viewer left
    clock.advance(2)
    relay.run_once()
    assert len(console.demand_gets) == 2
    got[0] = JPEG
    clock.advance(2)
    relay.run_once()  # idle now: no picture until the idle interval passes
    assert len(console.puts) == 1
    clock.advance(30)
    relay.run_once()
    assert len(console.puts) == 2
