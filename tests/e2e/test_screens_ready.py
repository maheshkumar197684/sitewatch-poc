"""Screenshot readiness (R4): the polish items a sales screenshot would show.

Each test pins one visible detail: where the verdict chip sits on a camera picture, what an
empty picture frame says, site status wording, count grammar, the mockup's failed-login marker
and tab row, and that the browser and server time helpers agree on US zone names.
"""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

from sitewatch.console.timefmt import us_time
from tests.e2e.support import Ingest
from tests.e2e.test_console_ui import login
from tests.e2e.test_live_ui import put_picture, tile
from tests.e2e.test_looks import LOOKS, mock_tab, open_mockup_in, set_look
from tests.e2e.test_video_ui import hold_video, stub_config, vtile

pytestmark = pytest.mark.e2e

CSS = Path(__file__).resolve().parents[2] / "src/sitewatch/console/static/css/app.css"


def token(page: Page, name: str) -> str:
    """A CSS custom property resolved to the rgb() string getComputedStyle reports."""
    return page.evaluate(
        """name => { const d = document.createElement("div");
          d.style.color = `var(${name})`; document.body.append(d);
          const c = getComputedStyle(d).color; d.remove(); return c; }""",
        name,
    )


def frame_state(frame: Locator) -> dict[str, str]:
    return frame.evaluate(
        """f => { const a = getComputedStyle(f, "::after");
          return { content: a.content, color: a.color, display: a.display,
                   bg: getComputedStyle(f).backgroundColor }; }"""
    )


# --- live cameras and live video ----------------------------------------------------------


def chip_is_top_right(tile_: Locator) -> None:
    frame = tile_.locator(".live-frame").bounding_box()
    chip = tile_.locator(".live-badge").bounding_box()
    assert frame and chip
    # Burned-in camera labels sit top left: the chip keeps off them, in the top-right corner.
    assert chip["x"] > frame["x"] + frame["width"] / 2, (chip, frame)
    assert chip["x"] + chip["width"] <= frame["x"] + frame["width"]
    assert chip["y"] - frame["y"] < 24, (chip, frame)


@pytest.mark.parametrize("look", LOOKS)
def test_live_verdict_chip_keeps_off_the_camera_label(
    page: Page, console_url: str, ingest: Ingest, look: str
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    put_picture(console_url, "construction-b", "yard")
    ingest.incident(verdict="ALERT", camera="yard")
    set_look(page, console_url, look)
    login(page, console_url)
    page.goto(f"{console_url}/live")
    t = tile(page, "yard")
    expect(t.locator(".live-badge .vchip-alert")).to_be_visible()
    chip_is_top_right(t)


def test_video_verdict_chip_keeps_off_the_camera_label(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online"})
    ingest.incident(verdict="REVIEW", camera="yard")
    stub_config(page)
    hold_video(page)
    login(page, console_url)
    page.goto(f"{console_url}/video")
    t = vtile(page, "yard")
    expect(t.locator(".live-badge .vchip-review")).to_be_visible()
    chip_is_top_right(t)


@pytest.mark.parametrize("look", LOOKS)
def test_empty_live_frame_shows_a_centered_muted_state(
    page: Page, console_url: str, ingest: Ingest, look: str
) -> None:
    ingest.heartbeat("construction-b", {"yard": "offline", "gate": "online"})
    set_look(page, console_url, look)
    login(page, console_url)
    page.goto(f"{console_url}/live")
    off = tile(page, "yard").locator(".live-frame")
    waiting = tile(page, "gate").locator(".live-frame")
    expect(tile(page, "yard").get_by_test_id("live-status")).to_have_text("Camera offline")
    expect(tile(page, "gate").get_by_test_id("live-status")).to_have_text("No live picture yet")
    s = frame_state(off)
    assert s["content"] == '"Camera offline"', s
    assert s["color"] == token(page, "--media-text") and s["bg"] == token(page, "--media-bg")
    assert frame_state(waiting)["content"] == '"No live picture yet"'
    put_picture(console_url, "construction-b", "gate")
    expect(tile(page, "gate").get_by_test_id("live-status")).to_have_text(
        re.compile(r"updated \d+ s ago"), timeout=8000
    )
    assert frame_state(waiting)["content"] in ("none", "normal"), frame_state(waiting)


@pytest.mark.parametrize("look", LOOKS)
def test_connecting_video_tile_is_a_designed_state_not_black(
    page: Page, console_url: str, ingest: Ingest, look: str
) -> None:
    ingest.heartbeat("construction-b", {"yard": "online", "gate": "offline"})
    stub_config(page)
    hold_video(page)
    set_look(page, console_url, look)
    login(page, console_url)
    page.goto(f"{console_url}/video")
    t = vtile(page, "yard")
    expect(t.get_by_test_id("video-status")).to_have_text("Connecting\u2026")
    s = frame_state(t.locator(".live-frame"))
    assert s["content"] == '"Connecting\u2026"', s
    assert s["color"] == token(page, "--media-text")
    video_bg = t.locator("video").evaluate("v => getComputedStyle(v).backgroundColor")
    assert video_bg != "rgb(0, 0, 0)", video_bg
    off = frame_state(vtile(page, "gate").locator(".live-frame"))
    assert off["content"] == '"Camera offline"', off


# --- alerts page: sites panel and the strip ---------------------------------------------


def test_site_with_cameras_offline_reads_partly_online(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.heartbeat("retail-c", {"entrance": "online", "rear": "offline"})
    ingest.heartbeat("construction-b", {"yard": "offline"})
    ingest.heartbeat("warehouse-a", {"dock": "online"})
    login(page, console_url)
    rows = page.get_by_test_id("site-row")
    retail = rows.filter(has_text="Retail C")
    expect(retail).to_contain_text("Partly online")
    expect(retail).to_contain_text("1 of 2 cameras offline")
    status = retail.locator(".site-status > span").first
    assert status.evaluate("e => getComputedStyle(e).color") != token(page, "--ok")
    dot = retail.locator(".dot").evaluate("e => getComputedStyle(e).backgroundColor")
    assert dot != token(page, "--ok")
    construction = rows.filter(has_text="Construction B")
    expect(construction).to_contain_text("1 of 1 camera offline")
    warehouse = rows.filter(has_text="Warehouse A")
    expect(warehouse).to_contain_text("Online")
    expect(warehouse).not_to_contain_text("Partly")


def test_strip_counts_pluralize_and_only_non_zero_counts_are_colored(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.incident("r-1", verdict="REVIEW", site="retail-c", camera="entrance")
    login(page, console_url)
    header = page.get_by_test_id("noise-header")
    expect(header).to_contain_text("0 alerts · 1 review")
    assert header.locator('[data-k="alerts"]').get_attribute("class") in (None, "")
    ingest.incident("r-2", verdict="REVIEW", site="warehouse-a", camera="dock")
    expect(header).to_contain_text("0 alerts · 2 reviews")
    ingest.incident("a-1", verdict="ALERT")
    expect(header).to_contain_text("1 alert · 2 reviews")
    expect(header.locator('[data-k="alerts"]')).to_have_class("t-alert")
    expect(page.get_by_test_id("push-state")).to_have_text("Push off")


@pytest.mark.parametrize("look", LOOKS)
def test_action_confirmation_is_not_green(
    page: Page, console_url: str, ingest: Ingest, look: str
) -> None:
    """Green means "online" only: a saved action is confirmed in plain text."""
    ingest.incident(verdict="ALERT")
    set_look(page, console_url, look)
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Acknowledge").click()
    fb = page.get_by_test_id("action-feedback")
    expect(fb).to_have_class(re.compile(r"\bfeedback-ok\b"))
    color = fb.evaluate("e => getComputedStyle(e).color")
    assert color != token(page, "--ok") and color == token(page, "--text"), color


# --- next phase mockup -----------------------------------------------------------------


@pytest.mark.parametrize("look", LOOKS)
def test_find_cameras_failed_login_has_a_visible_marker(
    page: Page, console_url: str, look: str
) -> None:
    open_mockup_in(page, console_url, look)
    mock_tab(page, "Sites").click()
    card = page.get_by_test_id("mock-site").filter(has_text="Warehouse A")
    card.get_by_role("button", name="Find cameras").click()
    card.get_by_label("Select 192.168.10.12").check()
    card.get_by_label("Select 192.168.10.14").check()
    card.get_by_label("Camera login user").fill("viewer")
    card.get_by_label("Camera login password").fill("x")
    card.get_by_role("button", name="Test login").click()
    failed = card.locator(".find-status.is-failed")
    expect(failed).to_have_text("Login failed")
    style = failed.evaluate(
        "e => { const s = getComputedStyle(e); return [s.color, s.backgroundColor]; }"
    )
    assert style[0] == token(page, "--alert-strong"), style
    assert style[1] == "rgba(0, 0, 0, 0)", style  # a marked word, never a red fill
    ok = card.locator(".find-status.is-ok")
    expect(ok).to_have_text("Reachable — 2 streams found")


@pytest.mark.parametrize("look", LOOKS)
def test_supervisor_tab_reason_stays_on_the_tab_line(
    page: Page, console_url: str, look: str
) -> None:
    open_mockup_in(page, console_url, look)
    page.get_by_label("Viewing as").select_option("Supervisor")
    expect(page.locator(".tab-reason").first).to_be_visible()
    boxes = page.locator("#mock-tabs [role=tab]").evaluate_all(
        "ts => ts.map(t => { const r = t.getBoundingClientRect(); return [r.top, r.bottom]; })"
    )
    assert len({round(b[1]) for b in boxes}) == 1, boxes  # one underline line for every tab
    assert len({round(b[1] - b[0]) for b in boxes}) == 1, boxes
    # The reason sits on the label's line, so the open tab's underline stays under its label
    # instead of a second line's height below it.
    lines = page.locator("#mock-tabs [role=tab][aria-disabled=true]").first.evaluate(
        """t => { const l = t.querySelector(".tab-label").getBoundingClientRect();
          const r = t.querySelector(".tab-reason").getBoundingClientRect();
          return [l.top, l.bottom, (r.top + r.bottom) / 2, r.left - l.right]; }"""
    )
    assert lines[0] < lines[2] < lines[1], lines
    assert lines[3] >= 4, lines
    selected = page.locator("#mock-tabs [role=tab][aria-selected=true]").evaluate(
        """t => t.getBoundingClientRect().bottom
          - t.querySelector(".tab-label").getBoundingClientRect().bottom"""
    )
    assert selected <= 12, selected


MOCK_LABEL = re.compile(r"\(mockup\)|\(display only\)|\bMockup:", re.IGNORECASE)


def test_mockup_says_mockup_once_in_the_banner(page: Page, console_url: str) -> None:
    from tests.e2e.test_looks import mockup_states

    open_mockup_in(page, console_url, "navy")
    for state in mockup_states(page):
        text = page.locator("main").evaluate(
            """m => { const c = m.cloneNode(true); c.querySelector(".mockup-banner").remove();
              return c.innerText + " " + [...c.querySelectorAll("*")].flatMap(e =>
                ["aria-label", "title", "placeholder"].map(a => e.getAttribute(a) || ""))
                .join(" "); }"""
        )
        assert not MOCK_LABEL.search(text), (state, MOCK_LABEL.findall(text))
    expect(page.locator(".mockup-banner")).to_contain_text("Mockup: nothing is saved")


# --- static checks ---------------------------------------------------------------------


def test_old_setup_mockup_css_is_gone() -> None:
    css = CSS.read_text(encoding="utf-8")
    for sel in (
        ".setup",
        ".setup-main",
        ".setup-side",
        ".setup-actions",
        ".step",
        ".type-picker",
        ".type-card",
        ".type-name",
        ".type-desc",
        ".days",
        ".slider-row",
        ".slider-out",
        ".rules",
    ):
        assert not re.search(re.escape(sel) + r"(?![\w-])", css), sel


US_ZONES = [
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Phoenix",
    "America/Los_Angeles",
    "America/Anchorage",
    "Pacific/Honolulu",
    "America/Detroit",
    "America/Indiana/Indianapolis",
    "America/Boise",
    "UTC",
]
INSTANTS = [datetime(2026, 1, 15, 4, 5, tzinfo=UTC), datetime(2026, 7, 15, 4, 5, tzinfo=UTC)]


def test_browser_and_server_agree_on_us_zone_labels(page: Page, console_url: str) -> None:
    """Server pages (timefmt.py) and live rows (Wardline.time) print the same zone label.

    Parity is pinned for US zones and UTC only: outside the US the browser's en-US short names
    are offsets such as "GMT+1" while tzdata gives "CET", and every Wardline site is in the US.
    """
    login(page, console_url)
    cases = [(i.isoformat(), z) for i in INSTANTS for z in US_ZONES]
    js = page.evaluate(
        "cases => cases.map(([iso, tz]) => window.Wardline.time.format(iso, tz))", cases
    )
    py = [us_time(i, z) for i in INSTANTS for z in US_ZONES]
    assert js == py
    assert page.evaluate("window.Wardline.time.format('2026-12-24T05:00:00Z', 'America')") == (
        "5:00 AM UTC"
    )


def test_find_cameras_lists_the_sites_own_camera_as_already_added(
    page: Page, console_url: str
) -> None:
    """The example scan's first device is the camera the site already has, on every site
    (it used to be Warehouse A's wh_dock everywhere, a new device on Care D)."""
    from tests.e2e.test_console_ui import device_row, open_mockup, tab

    open_mockup(page, console_url)
    tab(page, "Sites").click()
    card = page.locator("#panel-sites").get_by_test_id("mock-site").filter(has_text="Care D")
    card.get_by_role("button", name="Find cameras").click()
    expect(card.get_by_role("table", name="Devices found")).to_be_visible()
    row = device_row(card, "192.168.10.11")
    expect(row).to_contain_text("care_exit")
    expect(row).to_contain_text("Already added")
    expect(card.get_by_role("table", name="Devices found")).not_to_contain_text("wh_dock")
