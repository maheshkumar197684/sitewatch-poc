"""Live video page: site picker, tile states, 4-at-a-time, fallback and retry, keyboard."""

import re
from typing import Any

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e.support import Ingest, Seeded, site_key
from tests.e2e.test_console_ui import TINY_JPEG, login

pytestmark = pytest.mark.e2e

VIDEO_URL = re.compile(r"/api/v1/video/[^/]+/[^/?]+\.mp4")
CONNECTING = "Connecting\u2026"
FALLBACK = "Video unavailable \u2014 showing live picture"


def stub_config(page: Page, enabled: bool = True) -> None:
    page.route("**/api/v1/video/config", lambda r: r.fulfill(json={"enabled": enabled}))


def hold_video(page: Page) -> list[str]:
    """Video requests are recorded and never answered: the tile stays on Connecting."""
    urls: list[str] = []
    page.route(VIDEO_URL, lambda route: urls.append(route.request.url))
    return urls


def fail_video(page: Page, status: int = 502) -> list[str]:
    urls: list[str] = []

    def handler(route: Any) -> None:
        urls.append(route.request.url)
        route.fulfill(status=status, body="upstream down")

    page.route(VIDEO_URL, handler)
    return urls


def put_picture(url: str, site: str, camera: str) -> None:
    httpx.put(
        f"{url}/api/v1/ingest/live/{camera}",
        content=TINY_JPEG,
        headers={"X-Site-Key": site_key(site), "Content-Type": "image/jpeg"},
    ).raise_for_status()


def vtile(page: Page, camera: str):  # type: ignore[no-untyped-def]
    return page.locator(f'[data-testid="video-tile"][data-camera="{camera}"]')


def open_video(page: Page, console_url: str, hash_: str = "") -> None:
    login(page, console_url)
    page.goto(f"{console_url}/video{hash_}")
    expect(page.get_by_role("heading", name="Live video")).to_be_visible()


def test_site_picker_filters_tiles_and_hash_survives_reload(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "online"})
    ingest.heartbeat("construction-b", {"yard": "online"})
    stub_config(page)
    hold_video(page)
    open_video(page, console_url)
    picker = page.locator("#video-site")
    expect(picker.locator("option")).to_have_text(
        ["Care D", "Construction B", "Retail C", "Warehouse A"]
    )
    # No hash: the first site that has cameras.
    expect(picker).to_have_value("construction-b")
    expect(vtile(page, "yard")).to_be_visible()
    expect(vtile(page, "dock")).to_have_count(0)
    picker.select_option("warehouse-a")
    expect(vtile(page, "dock")).to_be_visible()
    expect(vtile(page, "door")).to_be_visible()
    expect(vtile(page, "yard")).to_have_count(0)
    assert page.evaluate("location.hash") == "#site=warehouse-a"
    page.reload()
    expect(picker).to_have_value("warehouse-a")
    expect(vtile(page, "dock")).to_be_visible()
    expect(vtile(page, "yard")).to_have_count(0)


def test_first_four_play_and_play_button_stops_the_oldest(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    cams = [f"cam{i:02d}" for i in range(1, 6)]
    ingest.heartbeat("warehouse-a", {c: "online" for c in cams})
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=warehouse-a")
    for c in cams[:4]:
        expect(vtile(page, c).locator("video")).to_have_attribute(
            "src", f"/api/v1/video/warehouse-a/{c}.mp4"
        )
        expect(vtile(page, c).get_by_test_id("video-status")).to_have_text(CONNECTING)
    fifth = vtile(page, "cam05")
    expect(fifth.get_by_role("button", name="Play")).to_be_visible()
    expect(fifth.locator("video")).not_to_have_attribute("src", re.compile(r".+"))
    wait_urls(page, urls, 4)
    fifth.get_by_role("button", name="Play").click()
    expect(fifth.locator("video")).to_have_attribute("src", "/api/v1/video/warehouse-a/cam05.mp4")
    oldest = vtile(page, "cam01")
    expect(oldest.locator("video")).not_to_have_attribute("src", re.compile(r".+"))
    expect(oldest.get_by_role("button", name="Play")).to_be_visible()
    expect(page.locator("video[src]")).to_have_count(4)


def test_unavailable_video_shows_live_picture_and_retries_no_sooner_than_30s(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    page.clock.install()
    stub_config(page)
    urls = fail_video(page)
    open_video(page, console_url, "#site=construction-b")
    t = vtile(page, "yard")
    expect(t.get_by_test_id("video-status")).to_have_text(FALLBACK)
    expect(t.locator("img")).to_be_visible()
    expect(t.locator("img")).to_have_attribute(
        "src", re.compile(r"^/api/v1/live/construction-b/yard\.jpg")
    )
    wait_urls(page, urls, 1)
    page.clock.fast_forward(20_000)
    page.wait_for_timeout(300)
    assert len(urls) == 1, "retried before 30 s"
    page.clock.fast_forward(11_000)
    expect(t.get_by_test_id("video-status")).to_have_text(FALLBACK)
    wait_urls(page, urls, 2)
    page.wait_for_timeout(1500)
    assert len(urls) == 2, "tight retry loop"


def test_stream_that_never_connects_falls_back(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    page.clock.install()
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    status = vtile(page, "yard").get_by_test_id("video-status")
    expect(status).to_have_text(CONNECTING)
    page.clock.fast_forward(16_000)
    expect(status).to_have_text(FALLBACK)
    expect(vtile(page, "yard").locator("video[src]")).to_have_count(0)
    wait_urls(page, urls, 1)


def test_alert_camera_is_highlighted_with_badge(
    page: Page, console_url: str, seeded: Seeded
) -> None:
    stub_config(page)
    hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    t = vtile(page, "yard")
    badge = t.get_by_role("link", name="ALERT")
    expect(badge).to_be_visible(timeout=6000)
    assert (badge.get_attribute("href") or "").endswith(f"#incident={seeded.alert_ids[0]}")
    expect(t).to_have_class(re.compile(r"\bis-alert\b"))


def test_offline_camera_requests_no_video(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.heartbeat("retail-c", {"entrance": "offline"})
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=retail-c")
    t = vtile(page, "entrance")
    expect(t.get_by_test_id("video-status")).to_have_text("Camera offline")
    page.wait_for_timeout(1500)
    assert urls == []
    expect(t.locator("video[src]")).to_have_count(0)


def test_not_configured_shows_message_and_requests_no_video(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    stub_config(page, enabled=False)
    urls = hold_video(page)
    open_video(page, console_url)
    expect(page.get_by_test_id("video-empty")).to_have_text("Live video is not configured")
    page.wait_for_timeout(1500)
    assert urls == []
    expect(page.locator('[data-testid="video-tile"]')).to_have_count(0)


def test_switching_site_and_leaving_empty_every_video(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "online"})
    ingest.heartbeat("construction-b", {"yard": "online"})
    stub_config(page)
    hold_video(page)
    open_video(page, console_url, "#site=warehouse-a")
    expect(page.locator("video[src]")).to_have_count(2)
    page.locator("#video-site").select_option("construction-b")
    expect(page.locator("video[src]")).to_have_count(1)
    expect(page.locator("video[src]").first).to_have_attribute(
        "src", "/api/v1/video/construction-b/yard.mp4"
    )
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    # page.evaluate, not a locator: locators wait for the pending navigation to finish.
    assert page.evaluate("document.querySelectorAll('video[src]').length") == 0
    assert page.evaluate("document.querySelectorAll('video').length") == 1


def test_enter_enlarges_and_escape_returns_focus(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    stub_config(page)
    hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    t = vtile(page, "yard")
    expect(t.get_by_test_id("video-status")).to_have_text(CONNECTING)
    page.locator("#video-site").focus()
    page.keyboard.press("Tab")
    expect(t).to_be_focused()
    page.keyboard.press("Enter")
    expect(t).to_have_class(re.compile(r"\bis-large\b"))
    expect(t.locator("video[src]")).to_have_count(1)  # the same stream keeps running
    page.keyboard.press("Escape")
    expect(t).not_to_have_class(re.compile(r"\bis-large\b"))
    expect(t).to_be_focused()


def wait_urls(page: Page, urls: list[str], n: int, timeout_s: float = 6) -> None:
    """Wait until the route handler has recorded n requests (it runs asynchronously)."""
    for _ in range(int(timeout_s * 10)):
        if len(urls) >= n:
            break
        page.wait_for_timeout(100)
    assert len(urls) == n, len(urls)


def fire(page: Page, camera: str, event: str) -> None:
    """Drive the tile's state machine like the browser would (no H.264 in test Chromium)."""
    vtile(page, camera).locator("video").dispatch_event(event)


def test_offline_flap_does_not_skip_the_30s_retry_gate(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    page.clock.install()
    stub_config(page)
    urls = fail_video(page)
    open_video(page, console_url, "#site=construction-b")
    status = vtile(page, "yard").get_by_test_id("video-status")
    expect(status).to_have_text(FALLBACK)
    wait_urls(page, urls, 1)
    ingest.heartbeat("construction-b", {"yard": "offline"})
    expect(status).to_have_text("Camera offline", timeout=6000)
    ingest.heartbeat("construction-b", {"yard": "online"})
    expect(status).to_have_text(FALLBACK, timeout=6000)
    page.wait_for_timeout(500)
    assert len(urls) == 1, "relay retried inside 30 s after the camera came back"
    page.clock.fast_forward(31_000)
    expect(status).to_have_text(FALLBACK)
    wait_urls(page, urls, 2)


def test_error_after_playing_falls_back_and_waits_30s(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    page.clock.install()
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    status = vtile(page, "yard").get_by_test_id("video-status")
    expect(status).to_have_text(CONNECTING)
    fire(page, "yard", "playing")
    expect(status).to_have_text("Live video")
    fire(page, "yard", "error")  # ran for under 30 s: a failure, not a quiet reconnect
    expect(status).to_have_text(FALLBACK)
    expect(vtile(page, "yard").locator("img")).to_be_visible()
    expect(vtile(page, "yard").locator("video[src]")).to_have_count(0)
    page.clock.fast_forward(20_000)
    page.wait_for_timeout(300)
    assert len(urls) == 1, "retried before 30 s"
    page.clock.fast_forward(11_000)
    expect(status).to_have_text(CONNECTING)
    wait_urls(page, urls, 2)


def test_long_run_ended_reconnects_quietly_once(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    page.clock.install()
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    status = vtile(page, "yard").get_by_test_id("video-status")
    fire(page, "yard", "playing")
    expect(status).to_have_text("Live video")
    page.clock.fast_forward(35_000)
    fire(page, "yard", "ended")  # the server's 10 minute cut, or a revoked session
    expect(status).to_have_text(CONNECTING)  # no fallback copy
    expect(vtile(page, "yard").locator("video")).to_have_attribute(
        "src", "/api/v1/video/construction-b/yard.mp4"
    )
    expect(vtile(page, "yard").locator("img[src]")).to_have_count(0)
    page.wait_for_timeout(300)
    wait_urls(page, urls, 2)
    # The reconnect dies quickly: that is a failure, so the 30 s gate applies.
    fire(page, "yard", "playing")
    fire(page, "yard", "ended")
    expect(status).to_have_text(FALLBACK)
    page.clock.fast_forward(20_000)
    page.wait_for_timeout(300)
    assert len(urls) == 2, "tight reconnect loop"
    page.clock.fast_forward(11_000)
    expect(status).to_have_text(CONNECTING)
    wait_urls(page, urls, 3)


def test_stalled_while_playing_ends_the_stream_after_a_grace_period(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    page.clock.install()
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    status = vtile(page, "yard").get_by_test_id("video-status")
    fire(page, "yard", "playing")
    expect(status).to_have_text("Live video")
    fire(page, "yard", "stalled")
    page.clock.fast_forward(5_000)
    page.wait_for_timeout(200)
    expect(status).to_have_text("Live video")  # a short stall is tolerated
    page.clock.fast_forward(6_000)
    expect(status).to_have_text(FALLBACK)
    wait_urls(page, urls, 1)


def test_signed_out_during_polling_goes_to_login_and_stops_videos(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    stub_config(page)
    urls = hold_video(page)
    open_video(page, console_url, "#site=construction-b")
    expect(vtile(page, "yard").locator("video[src]")).to_have_count(1)
    wait_urls(page, urls, 1)
    # The navigation to /login stays pending, so the old document is still alive and its
    # videos can be inspected: sign-out must have emptied them before navigating.
    logins: list[str] = []
    page.route("**/login", lambda route: logins.append(route.request.url))
    page.route("**/api/v1/live/cameras", lambda r: r.fulfill(status=401, json={}))
    for _ in range(80):
        if logins:
            break
        page.wait_for_timeout(100)
    assert logins, "no navigation to /login"
    # page.evaluate, not a locator: locators wait for the pending navigation to finish.
    assert page.evaluate("document.querySelectorAll('video[src]').length") == 0
    assert page.evaluate("document.querySelectorAll('video').length") == 1
    status = page.evaluate("document.querySelector('[data-testid=video-status]').textContent")
    assert status == "Not playing"
    page.wait_for_timeout(1500)
    assert len(urls) == 1, "video requested after sign-out"
