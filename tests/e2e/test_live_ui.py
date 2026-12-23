"""Live cameras page: refreshing pictures, tile states, ALERT highlight, many cameras, keyboard."""

import re
import time
from collections.abc import Callable

import httpx
import pytest
from playwright.sync_api import Page, expect

from sitewatch.console.live import LiveStore
from tests.e2e.support import Ingest, LiveServer, Seeded, site_key
from tests.e2e.test_console_ui import TINY_JPEG, login

pytestmark = pytest.mark.e2e

PICTURE_URL = re.compile(r"/api/v1/live/[^/]+/[^/?]+\.jpg")


def put_picture(url: str, site: str, camera: str) -> None:
    r = httpx.put(
        f"{url}/api/v1/ingest/live/{camera}",
        content=TINY_JPEG,
        headers={"X-Site-Key": site_key(site), "Content-Type": "image/jpeg"},
    )
    r.raise_for_status()


def tile(page: Page, camera: str):  # type: ignore[no-untyped-def]
    return page.locator(f'[data-testid="live-tile"][data-camera="{camera}"]')


def wait_until(page: Page, cond: Callable[[], bool], timeout_s: float = 6) -> None:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if cond():
            return
        page.wait_for_timeout(100)
    raise AssertionError("condition not met in time")


def open_live(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.goto(f"{console_url}/live")
    expect(page.get_by_role("heading", name="Live cameras")).to_be_visible()


def test_live_grid_shows_cameras_and_refreshes(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    requests: list[str] = []
    page.on("request", lambda r: requests.append(r.url) if PICTURE_URL.search(r.url) else None)
    open_live(page, console_url)
    t = tile(page, "yard")
    expect(t.get_by_test_id("live-status")).to_have_text(re.compile(r"updated \d+ s ago"))
    expect(t.locator("img.live-img")).to_be_visible()
    wait_until(page, lambda: len(requests) >= 1)
    put_picture(console_url, "construction-b", "yard")
    before = len(requests)
    wait_until(page, lambda: len(requests) > before, timeout_s=3.5)
    assert all("/api/v1/live/construction-b/yard.jpg" in u for u in requests)


def test_live_tile_states(page: Page, console_url: str, ingest: Ingest, server: LiveServer) -> None:
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "online"})
    ingest.heartbeat("retail-c", {"entrance": "offline"})
    put_picture(console_url, "warehouse-a", "dock")
    open_live(page, console_url)
    expect(tile(page, "dock").get_by_test_id("live-status")).to_have_text(
        re.compile(r"updated \d+ s ago")
    )
    expect(tile(page, "door").get_by_test_id("live-status")).to_have_text("No live picture yet")
    expect(tile(page, "entrance").get_by_test_id("live-status")).to_have_text("Camera offline")
    server.clock.advance(11)
    expect(tile(page, "dock").get_by_test_id("live-status")).to_have_text(
        "No recent picture", timeout=6000
    )
    expect(tile(page, "dock")).to_have_class(re.compile(r"\bis-stale\b"))


def test_live_alert_highlight(page: Page, console_url: str, ingest: Ingest, seeded: Seeded) -> None:
    put_picture(console_url, "construction-b", "yard")
    open_live(page, console_url)
    t = tile(page, "yard")
    badge = t.get_by_role("link", name="ALERT")
    expect(badge).to_be_visible(timeout=6000)
    iid = seeded.alert_ids[0]
    assert (badge.get_attribute("href") or "").endswith(f"#incident={iid}")
    expect(t).to_have_class(re.compile(r"\bis-alert\b"))
    # A REVIEW camera is highlighted amber, without the ALERT badge.
    expect(tile(page, "entrance").get_by_role("link", name="REVIEW")).to_be_visible()
    other = page.context.new_page()
    other.goto(f"{console_url}/#incident={iid}")
    other.get_by_role("button", name="Acknowledge").click()
    expect(other.get_by_test_id("action-feedback")).not_to_be_empty()
    other.close()
    expect(badge).to_have_count(0, timeout=8000)
    expect(t).not_to_have_class(re.compile(r"\bis-alert\b"))


def test_live_many_cameras(page: Page, console_url: str, ingest: Ingest) -> None:
    cams = [f"cam{i:02d}" for i in range(1, 26)]
    ingest.heartbeat("warehouse-a", {c: "online" for c in cams})
    ingest.heartbeat("construction-b", {"yard": "online"})
    for c in cams:
        put_picture(console_url, "warehouse-a", c)
    inflight: set[str] = set()
    peak = [0]
    seen: list[str] = []

    def on_request(r) -> None:  # type: ignore[no-untyped-def]
        if PICTURE_URL.search(r.url):
            inflight.add(r.url)
            seen.append(r.url)
            peak[0] = max(peak[0], len(inflight))

    def on_done(r) -> None:  # type: ignore[no-untyped-def]
        inflight.discard(r.url)

    page.on("request", on_request)
    page.on("requestfinished", on_done)
    page.on("requestfailed", on_done)
    open_live(page, console_url)
    expect(page.locator('[data-testid="live-tile"]')).to_have_count(26)
    page.locator("#live-site").select_option("warehouse-a")
    visible = page.locator('[data-testid="live-tile"]:not([hidden])')
    expect(visible).to_have_count(25)
    assert tile(page, "yard").is_hidden()
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    page.wait_for_timeout(2500)
    assert any("/cam01.jpg" in u for u in seen)
    assert not any("/cam25.jpg" in u for u in seen), "off-screen tile was requested"
    tile(page, "cam25").scroll_into_view_if_needed()
    wait_until(page, lambda: any("/cam25.jpg" in u for u in seen))
    page.wait_for_timeout(2500)
    assert 1 <= peak[0] <= 3, peak[0]
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def test_live_tile_keyboard_enlarge(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    open_live(page, console_url)
    t = tile(page, "yard")
    expect(t.get_by_test_id("live-status")).to_have_text(re.compile(r"updated"))
    page.locator("#live-site").focus()
    page.keyboard.press("Tab")
    expect(t).to_be_focused()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("img")).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(t).to_be_focused()


def test_live_recovers_after_console_restart(
    page: Page, console_url: str, ingest: Ingest, server: LiveServer
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    open_live(page, console_url)
    status = tile(page, "yard").get_by_test_id("live-status")
    expect(status).to_have_text(re.compile(r"updated"))
    # The console process restarts: pictures are gone, requests fail for a moment.
    page.route("**/api/v1/live/**", lambda route: route.abort())
    server.app.state.live = LiveStore(server.clock)
    page.wait_for_timeout(2500)
    page.unroute("**/api/v1/live/**")
    expect(status).to_have_text("No live picture yet", timeout=8000)
    put_picture(console_url, "construction-b", "yard")
    expect(status).to_have_text(re.compile(r"updated \d+ s ago"), timeout=8000)
    expect(tile(page, "yard").locator("img.live-img")).to_be_visible()


def test_live_list_poll_resumes_after_hung_response(
    page: Page, console_url: str, ingest: Ingest, server: LiveServer
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    open_live(page, console_url)
    status = tile(page, "yard").get_by_test_id("live-status")
    expect(status).to_have_text(re.compile(r"updated"))
    held = [0]

    def hold(route) -> None:  # type: ignore[no-untyped-def]
        if held[0] == 0:
            held[0] = 1  # never answer this one: the page must time it out
            return
        route.continue_()

    page.route("**/api/v1/live/cameras", hold)
    wait_until(page, lambda: held[0] == 1)
    # While the hung request is outstanding an ALERT appears; after the ~5 s timeout the next
    # poll must pick it up (only the camera list carries the highlight).
    ingest.incident(site="construction-b", camera="yard", verdict="ALERT")
    expect(tile(page, "yard").get_by_role("link", name="ALERT")).to_be_visible(timeout=12000)


def test_live_tile_says_picture_unavailable_when_the_image_fails(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    open_live(page, console_url)
    status = tile(page, "yard").get_by_test_id("live-status")
    expect(status).to_have_text(re.compile(r"updated \d+ s ago"))
    page.route(PICTURE_URL, lambda route: route.fulfill(status=500, body="boom"))
    expect(status).to_have_text("Picture unavailable", timeout=6000)
    page.unroute(PICTURE_URL)
    put_picture(console_url, "construction-b", "yard")
    expect(status).to_have_text(re.compile(r"updated \d+ s ago"), timeout=8000)


def test_live_empty_filter_message(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.heartbeat("warehouse-a", {"dock": "online"})
    open_live(page, console_url)
    expect(tile(page, "dock")).to_be_visible()
    page.locator("#live-site").select_option("construction-b")
    empty = page.get_by_test_id("live-empty")
    expect(empty).to_have_text("No cameras reported for this site.")
    page.locator("#live-site").select_option("")
    expect(empty).to_be_hidden()


def test_live_list_failure_before_first_answer_says_so(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.route("**/api/v1/live/cameras", lambda route: route.abort())
    page.goto(f"{console_url}/live")
    expect(page.get_by_test_id("live-empty")).to_have_text(
        "Cannot reach the console, retrying\u2026", timeout=6000
    )
    page.unroute("**/api/v1/live/cameras")
    expect(page.get_by_test_id("live-empty")).not_to_have_text(
        re.compile(r"Cannot reach"), timeout=6000
    )
