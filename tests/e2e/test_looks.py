"""Wardline brand, the two console looks (Navy frame, Control room) and the side-menu shell."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, Request, expect

from tests.e2e import support
from tests.e2e.support import Ingest, LiveServer, live_server
from tests.e2e.test_console_ui import login

pytestmark = pytest.mark.e2e

KEY = "wardline.look"
PAGES = ["/", "/live", "/video", "/noise", "/audit", "/archive", "/results", "/next-phase"]
NAV = [
    "Alerts", "Live cameras", "Live video", "Noise vs alerts", "Audit", "Archive", "Results",
    "Next phase",
]  # fmt: skip
LONG = "Northwest Regional Distribution Center, Loading Yard Gate 7 East"  # 64 chars
LONG_CAM = "loading_dock_north_gate_seven_overhead_ptz_camera_with_long_name"  # 64 chars

# Runs before any page script: records the look the moment <body> is parsed, so a look applied
# late (deferred script, DOMContentLoaded handler) is caught. That is what causes a light flash.
RECORD_LOOK_AT_BODY = """
(() => {
  window.__lookAtBody = "unset";
  const mo = new MutationObserver(() => {
    if (document.body && window.__lookAtBody === "unset") {
      window.__lookAtBody = document.documentElement.getAttribute("data-look");
      mo.disconnect();
    }
  });
  mo.observe(document, { childList: true, subtree: true });
})();
"""

BLOCK_STORAGE = """
Object.defineProperty(window, "localStorage", {
  configurable: true,
  get() { throw new DOMException("The operation is insecure.", "SecurityError"); },
});
"""


def look_attr(page: Page) -> str | None:
    return page.evaluate("document.documentElement.getAttribute('data-look')")


def switch(page: Page):  # type: ignore[no-untyped-def]
    return page.get_by_test_id("look-switch")


def collect_problems(page: Page) -> list[str]:
    problems: list[str] = []
    page.on(
        "console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None
    )
    page.on("pageerror", lambda e: problems.append(str(e)))
    return problems


def test_default_is_navy_frame(page: Page, console_url: str) -> None:
    login(page, console_url)
    assert look_attr(page) is None
    sw = switch(page)
    expect(sw).to_have_text("Look: Navy frame")
    expect(sw).to_have_attribute("aria-pressed", "false")
    assert page.evaluate("window.Wardline.look.get()") == "navy"


def test_switch_to_control_room_survives_reload(page: Page, console_url: str) -> None:
    login(page, console_url)
    switch(page).click()
    assert look_attr(page) == "control-room"
    expect(switch(page)).to_have_attribute("aria-pressed", "true")
    expect(switch(page)).to_have_text("Look: Control room")
    assert page.evaluate(f"localStorage.getItem('{KEY}')") == "control-room"
    page.reload()
    assert look_attr(page) == "control-room"
    expect(switch(page)).to_have_text("Look: Control room")
    assert page.evaluate("window.Wardline.look.get()") == "control-room"
    switch(page).click()
    assert look_attr(page) is None
    expect(switch(page)).to_have_text("Look: Navy frame")
    expect(switch(page)).to_have_attribute("aria-pressed", "false")
    page.evaluate("window.Wardline.look.set('control-room')")
    assert look_attr(page) == "control-room"
    expect(switch(page)).to_have_text("Look: Control room")


def test_invalid_stored_look_falls_back_to_navy(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.evaluate(f"localStorage.setItem('{KEY}', 'purple<script>')")
    problems = collect_problems(page)
    page.reload()
    assert look_attr(page) is None
    expect(switch(page)).to_have_text("Look: Navy frame")
    assert page.evaluate("window.Wardline.look.get()") == "navy"
    assert problems == []


def test_storage_that_throws_still_renders_and_switches(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.add_init_script(BLOCK_STORAGE)
    problems = collect_problems(page)
    page.reload()
    expect(page.locator("main")).to_be_visible()
    assert look_attr(page) is None
    switch(page).click()  # works for this page view even though nothing can be stored
    assert look_attr(page) == "control-room"
    expect(switch(page)).to_have_text("Look: Control room")
    assert problems == []


def test_look_is_applied_before_body_is_parsed(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.evaluate(f"localStorage.setItem('{KEY}', 'control-room')")
    page.add_init_script(RECORD_LOOK_AT_BODY)
    for path in ["/", "/login"]:
        page.goto(f"{console_url}{path}")
        assert page.evaluate("window.__lookAtBody") == "control-room", path
    # theme.js is a blocking script ahead of the stylesheet, on every page.
    for path in ["/", "/live", "/login"]:
        html = page.request.get(f"{console_url}{path}").text()
        head = html[: html.index("</head>")]
        tag = re.search(r'<script src="/static/js/theme\.js"[^>]*>', head)
        assert tag is not None, path
        assert "defer" not in tag.group(0) and "async" not in tag.group(0)
        assert head.index("/static/js/theme.js") < head.index("/static/css/app.css")


def test_login_page_honors_stored_look(page: Page, console_url: str) -> None:
    page.goto(f"{console_url}/login")
    assert look_attr(page) is None
    page.evaluate(f"localStorage.setItem('{KEY}', 'control-room')")
    page.reload()
    assert look_attr(page) == "control-room"
    bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert bg == "rgb(14, 17, 20)"  # Control room graphite #0e1114


def test_tokens_per_look(page: Page, console_url: str) -> None:
    login(page, console_url)

    def tokens() -> dict[str, str]:
        return page.evaluate(
            """() => { const s = getComputedStyle(document.documentElement);
            const o = {}; for (const k of ["--bg","--panel","--line","--text","--muted","--accent",
              "--focus","--alert","--review","--ok","--radius"])
              o[k] = s.getPropertyValue(k).trim();
            return o; }"""
        )

    navy = tokens()
    assert navy["--bg"] == "#eef1f5" and navy["--panel"] == "#ffffff"
    assert navy["--text"] == "#1b2430" and navy["--muted"] == "#5d6978"
    assert navy["--accent"] == "#1f5fbf" and navy["--focus"] == "#1f5fbf"
    assert navy["--alert"] == "#c62828" and navy["--review"] == "#d98e04"
    assert navy["--ok"] == "#2e7d32"
    assert int(navy["--radius"].removesuffix("px")) <= 4
    side = page.evaluate("getComputedStyle(document.querySelector('.side')).backgroundColor")
    assert side == "rgb(15, 34, 56)"  # #0f2238
    switch(page).click()
    room = tokens()
    assert room["--bg"] == "#0e1114" and room["--panel"] == "#161b20"
    assert room["--line"] == "#22282e" and room["--text"] == "#e6e9ec"
    assert room["--review"] == "#e8a33c" and room["--focus"] == "#f1f3f5"
    assert room["--alert"] == "#c8372d" and room["--radius"] in ("0", "0px")


def test_nav_order_and_text(page: Page, console_url: str) -> None:
    login(page, console_url)
    links = page.get_by_role("navigation", name="Main").get_by_role("link")
    expect(links).to_have_text(NAV)
    hrefs = links.evaluate_all("els => els.map(e => e.getAttribute('href'))")
    assert hrefs == PAGES
    expect(links.first).to_have_attribute("aria-current", "page")


def test_status_strip_holds_header_items(page: Page, console_url: str) -> None:
    login(page, console_url)
    strip = page.locator("#status-strip")
    expect(strip.get_by_test_id("noise-header")).to_be_visible()
    expect(strip.get_by_test_id("push-state")).to_be_visible()
    assert strip.locator("#demo-time").count() == 1
    expect(strip.get_by_role("heading", level=1)).to_have_text("Alerts")
    side = page.locator(".side")
    expect(side.get_by_role("button", name="Sign out")).to_be_visible()
    expect(side.get_by_text("guard", exact=True)).to_be_visible()


def test_brand_is_wardline_everywhere(page: Page, console_url: str) -> None:
    page.goto(f"{console_url}/login")
    assert page.title().endswith("· Wardline")
    assert "SiteWatch" not in page.locator("body").inner_text()
    expect(page.locator(".wordmark")).to_have_text("Wardline")
    login(page, console_url)
    for path in PAGES:
        page.goto(f"{console_url}{path}")
        assert page.title().endswith("· Wardline"), path
        text = page.locator("html").evaluate(
            """root => root.innerText + " " + [...root.querySelectorAll("*")].flatMap(e =>
              ["aria-label", "title", "alt", "placeholder"].map(a => e.getAttribute(a) || ""))
              .join(" ")"""
        )
        assert "SiteWatch" not in text, path
        expect(page.locator(".side .wordmark")).to_have_text("Wardline")


def test_fonts_are_self_hosted(page: Page, console_url: str) -> None:
    requests: list[str] = []

    def on_request(r: Request) -> None:
        requests.append(r.url)

    page.on("request", on_request)
    login(page, console_url)
    page.evaluate("document.fonts.ready.then(() => true)")
    assert page.evaluate("document.fonts.check('16px \"IBM Plex Sans\"')")
    family = page.evaluate("getComputedStyle(document.body).fontFamily")
    assert family.startswith('"IBM Plex Sans"')
    fonts = [u for u in requests if u.endswith(".woff2")]
    assert fonts and all(u.startswith(f"{console_url}/static/fonts/") for u in fonts)
    assert all(u.startswith(console_url) for u in requests if u.startswith("http"))
    licence = page.request.get(f"{console_url}/static/fonts/OFL.txt")
    assert licence.ok and "SIL OPEN FONT LICENSE" in licence.text()


@pytest.fixture
def long_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LiveServer]:
    sites = [(s, LONG if s == "construction-b" else n, t, z) for s, n, t, z in support.SITES]
    monkeypatch.setattr(support, "SITES", sites)
    with live_server(tmp_path) as srv:
        yield srv


@pytest.mark.parametrize("look", ["navy", "control-room"])
def test_long_names_do_not_break_shell_at_1366(
    page: Page, long_server: LiveServer, look: str
) -> None:
    assert len(LONG) == 64 and len(LONG_CAM) == 64
    url = long_server.url
    ingest = Ingest(url, long_server.clock)
    try:
        ingest.incident(verdict="ALERT", camera=LONG_CAM)
        ingest.heartbeat("construction-b", {LONG_CAM: "online"})
    finally:
        ingest.close()
    page.set_viewport_size({"width": 1366, "height": 768})
    login(page, url)
    page.evaluate(f"window.Wardline.look.set('{look}')")
    expect(page.get_by_test_id("queue-row").first).to_contain_text(LONG)
    page.get_by_test_id("queue-row").first.click()
    expect(page.get_by_test_id("detail")).to_contain_text(LONG_CAM)
    for path in ["/", "/live", "/video"]:
        if path != "/":
            page.goto(f"{url}{path}")
        m = page.evaluate(
            """() => { const r = s => document.querySelector(s).getBoundingClientRect();
            const side = document.querySelector('.side');
            const strip = document.querySelector('#status-strip');
            return { doc: document.documentElement.scrollWidth, vw: innerWidth,
              side: r('.side').width, sideOver: side.scrollWidth - side.clientWidth,
              strip: r('#status-strip').height, stripOver: strip.scrollWidth - strip.clientWidth,
              stripRight: r('#status-strip').right }; }"""
        )
        assert m["doc"] <= m["vw"], (path, m)
        assert m["sideOver"] <= 0 and m["stripOver"] <= 0, (path, m)
        assert m["stripRight"] <= m["vw"] and m["strip"] <= 64, (path, m)
        assert 200 <= m["side"] <= 260, (path, m)


# Every rendered element's computed colors, classified. Amber is the Control room accent and may
# only mark the active nav item and REVIEW; saturated green/red fills are only the ALERT chip and
# the danger button (plus the online status dot: green is the "online" color).
SCAN_COLORS = """
() => {
  const AMBER = "rgb(232, 163, 60)";
  const REVIEW = ".vchip-review, .qrow-review, .t-review, .n-review, .stat-review, .is-review";
  const FILL_OK = ".vchip-alert, .btn-danger, .dot-on";
  const parse = c => (c.match(/[\\d.]+/g) || []).map(Number);
  const hue = ([r, g, b]) => {
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
    if (!d) return [0, 0];
    let h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
    h = (h * 60 + 360) % 360;
    return [h, d];
  };
  const bad = [];
  const name = e => e.tagName.toLowerCase() + (e.id ? "#" + e.id : "") +
    (typeof e.className === "string" && e.className.trim()
      ? "." + e.className.trim().split(/\\s+/).join(".") : "");
  for (const e of document.querySelectorAll("body *")) {
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const s = getComputedStyle(e);
    if (s.visibility === "hidden") continue;
    const review = e.closest(REVIEW);
    const navMarker = e.matches('.nav a[aria-current="page"]');
    const props = ["color", "background-color", "border-top-color", "border-right-color",
      "border-bottom-color", "border-left-color"];
    for (const p of props) {
      if (s.getPropertyValue(p) !== AMBER) continue;
      const width = p.startsWith("border") ? s.getPropertyValue(p.replace("color", "width")) : "1";
      if (parseFloat(width) === 0) continue;
      if (review || (navMarker && p === "border-left-color")) continue;
      bad.push("amber " + p + " on " + name(e));
    }
    const bg = parse(s.backgroundColor);
    if (bg.length === 4 && bg[3] === 0) continue;
    const [h, chroma] = hue(bg);
    if (chroma < 60) continue;
    const red = h < 20 || h > 340, green = h > 80 && h < 170;
    if ((red || green) && !e.matches(FILL_OK))
      bad.push((red ? "red" : "green") + " fill on " + name(e));
  }
  return bad;
}
"""


def test_control_room_amber_and_fills_are_restricted(
    page: Page, console_url: str, ingest: Ingest, server: LiveServer
) -> None:
    from datetime import timedelta

    ingest.incident(verdict="ALERT", camera="yard")
    ingest.incident(verdict="REVIEW", site="retail-c", camera="entrance")
    far = server.clock.now() + timedelta(days=400)
    ingest.incident(verdict="ALERT", camera="skewcam", started_at=far, updated_at=far)
    ingest.heartbeat("retail-c", {"entrance": "online"}, skew_s=-900)
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "offline"})
    login(page, console_url)
    page.evaluate("window.Wardline.look.set('control-room')")
    page.get_by_test_id("queue-row").first.click()
    expect(page.get_by_role("button", name="Acknowledge")).to_be_visible()
    expect(page.get_by_test_id("clock-skew").first).to_be_visible()
    assert page.evaluate(SCAN_COLORS) == []
    # Acknowledge is the primary action; Escalate is an outline in the alert color.
    ack = page.get_by_role("button", name="Acknowledge")
    esc = page.get_by_role("button", name="Escalate")
    assert ack.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(230, 233, 236)"
    assert esc.evaluate("e => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)"
    assert esc.evaluate("e => getComputedStyle(e).color") == "rgb(255, 125, 114)"
    assert esc.evaluate("e => getComputedStyle(e).borderTopColor") == "rgb(200, 55, 45)"


def test_navy_action_buttons(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.incident(verdict="ALERT", camera="yard")
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    ack = page.get_by_role("button", name="Acknowledge")
    esc = page.get_by_role("button", name="Escalate")
    assert ack.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(31, 95, 191)"
    assert esc.evaluate("e => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)"
    assert esc.evaluate("e => getComputedStyle(e).borderTopColor") == "rgb(198, 40, 40)"


# ---------- R2: page bodies, US time format, contrast, casing ----------------------------------

LOOKS = ["navy", "control-room"]
BODY_PAGES = ["/", "/live", "/video", "/noise", "/audit", "/archive", "/results"]


def set_look(page: Page, url: str, look: str) -> None:
    page.goto(f"{url}/login")
    page.evaluate(f"localStorage.setItem('{KEY}', '{look}')")


def seed_results(server: LiveServer) -> None:
    from tests.console.test_results_page import make_report

    d = server.app.state.settings.data_dir / "results"
    d.mkdir(parents=True, exist_ok=True)
    (d / "score-20261222T060000Z.json").write_text(make_report().model_dump_json(), "utf-8")


def seed_every_state(server: LiveServer, ingest: Ingest) -> None:
    """Seeded night plus the warn and stale states each page can show."""
    from tests.e2e.test_archive_e2e import seed_archive
    from tests.e2e.test_live_ui import put_picture

    support.seed(ingest)
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "offline"})
    ingest.heartbeat("retail-c", {"entrance": "online"}, skew_s=-900)
    ingest.incident("e2e-raised", site="retail-c", camera="entrance", verdict="REVIEW")
    ingest.incident("e2e-raised", site="retail-c", camera="entrance", verdict="ALERT")
    put_picture(server.url, "construction-b", "yard")
    put_picture(server.url, "construction-b", "gate")
    seed_results(server)
    seed_archive(server, ingest)
    server.clock.advance(11)  # the live pictures are now stale
    put_picture(server.url, "construction-b", "gate")  # one fresh picture next to a stale one


def open_page(page: Page, url: str, path: str) -> None:
    from tests.e2e.test_video_ui import hold_video, stub_config

    if path == "/video":
        stub_config(page)
        hold_video(page)
    page.goto(f"{url}{path}")
    if path == "/":
        expect(page.get_by_test_id("queue-row").first).to_be_visible()
        page.get_by_test_id("queue-row").first.click()
        expect(page.get_by_role("button", name="Acknowledge")).to_be_visible()
    elif path == "/live":
        expect(page.locator(".live-tile.is-stale").first).to_be_visible(timeout=6000)
    elif path == "/video":
        expect(page.get_by_test_id("video-tile").first).to_be_visible(timeout=6000)
    elif path == "/archive":
        # A day with incidents, its list and one read-only detail open.
        page.locator('#calendar [data-day="2026-12-02"]').click()
        page.get_by_test_id("day-row").first.click()
        expect(page.get_by_test_id("history")).to_be_visible()
    page.evaluate("document.fonts.ready.then(() => true)")


def test_control_room_colors_are_restricted_on_every_page(
    page: Page, server: LiveServer, ingest: Ingest
) -> None:
    seed_every_state(server, ingest)
    login(page, server.url)
    page.evaluate("window.Wardline.look.set('control-room')")
    for path in BODY_PAGES:
        open_page(page, server.url, path)
        assert look_attr(page) == "control-room", path
        assert page.evaluate(SCAN_COLORS) == [], path


# WCAG AA, computed: every visible text run against its composited background. 4.5:1 for normal
# text, 3:1 for large text (24 px, or 18.66 px bold). Inactive (disabled) controls are exempt.
SCAN_CONTRAST = """
() => {
  const parse = c => { const v = (c.match(/[\\d.]+/g) || []).map(Number);
    return v.length === 3 ? [...v, 1] : v; };
  const over = (t, u) => [0, 1, 2].map(i => t[i] * t[3] + u[i] * (1 - t[3])).concat(1);
  const lin = x => { x /= 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; };
  const lum = c => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
  const ratio = (a, b) => { const x = lum(a), y = lum(b);
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const bgOf = e => {
    const layers = [];
    for (let n = e; n; n = n.parentElement) {
      const c = parse(getComputedStyle(n).backgroundColor);
      if (c[3] > 0) { layers.push(c); if (c[3] >= 1) break; }
    }
    let base = [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) base = over(layers[i], base);
    return base;
  };
  const name = e => e.tagName.toLowerCase() + (e.id ? "#" + e.id : "") +
    (typeof e.className === "string" && e.className.trim()
      ? "." + e.className.trim().split(/\\s+/).join(".") : "");
  const bad = [], seen = { text: 0, muted: 0, badge: 0 };
  for (const e of document.querySelectorAll("body *")) {
    if (e.closest("svg, option, script, [hidden], [disabled], [aria-disabled='true']")) continue;
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const s = getComputedStyle(e);
    if (s.visibility === "hidden") continue;
    let op = 1;
    for (let n = e; n; n = n.parentElement) op *= parseFloat(getComputedStyle(n).opacity);
    if (op < 1) continue;
    const bg = bgOf(e);
    const fg = over(parse(s.color), bg);
    const size = parseFloat(s.fontSize), weight = parseInt(s.fontWeight, 10);
    const need = size >= 24 || (size >= 18.66 && weight >= 700) ? 3 : 4.5;
    const got = ratio(fg, bg);
    seen.text++;
    if (e.closest(".muted")) seen.muted++;
    if (e.closest(".badge, .vchip, .result-chip, .status, .live")) seen.badge++;
    if (got + 0.005 < need)
      bad.push(name(e) + " " + JSON.stringify(e.textContent.trim().slice(0, 30)) + " " +
        got.toFixed(2) + " < " + need);
  }
  return { bad, seen };
}
"""


@pytest.mark.parametrize("look", LOOKS)
def test_every_page_meets_contrast(
    page: Page, server: LiveServer, ingest: Ingest, look: str
) -> None:
    seed_every_state(server, ingest)
    set_look(page, server.url, look)
    page.reload()
    page.evaluate("document.fonts.ready.then(() => true)")
    res = page.evaluate(SCAN_CONTRAST)
    assert res["bad"] == [], "/login"
    login(page, server.url)
    for path in BODY_PAGES:
        open_page(page, server.url, path)
        res = page.evaluate(SCAN_CONTRAST)
        assert res["bad"] == [], (path, look)
        assert res["seen"]["text"] >= 10 and res["seen"]["badge"] >= 1, (path, res["seen"])
        if path != "/video":
            assert res["seen"]["muted"] >= 1, (path, res["seen"])


@pytest.mark.parametrize("look", LOOKS)
def test_alert_row_visible_without_scrolling_at_1080p(
    page: Page, server: LiveServer, ingest: Ingest, look: str
) -> None:
    # 20 queued incidents; the two ALERTs are the oldest, so only the ordering keeps them on top.
    for i in range(2):
        ingest.incident(verdict="ALERT", camera=f"alert{i}", ago_s=3000 + i)
    for i in range(18):
        ingest.incident(verdict="REVIEW", site="retail-c", camera=f"cam{i}", ago_s=60 + i * 30)
    set_look(page, server.url, look)
    login(page, server.url)
    expect(page.get_by_test_id("queue-row")).to_have_count(20)
    assert page.viewport_size == {"width": 1920, "height": 1080}
    m = page.evaluate(
        """() => { const q = document.getElementById('queue').getBoundingClientRect();
        const a = document.querySelector('.qrow-alert').getBoundingClientRect();
        return { top: a.top, bottom: a.bottom, qTop: q.top, qBottom: q.bottom,
          scroll: document.scrollingElement.scrollTop,
          qScroll: document.getElementById('queue').scrollTop }; }"""
    )
    assert m["scroll"] == 0 and m["qScroll"] == 0, m
    assert m["top"] >= m["qTop"] - 1 and m["bottom"] <= min(m["qBottom"], 1080) + 1, m


US_CLOCK = r"\d{1,2}:\d{2}(?::\d{2})? (?:AM|PM) [A-Z]{2,5}"


def test_times_are_us_12_hour(page: Page, server: LiveServer, ingest: Ingest) -> None:
    seed_results(server)
    # NOW is 05:40 UTC on 12/22/2026; Construction B is in Denver (MST, UTC-7).
    ingest.incident(verdict="ALERT", site="construction-b", camera="yard", ago_s=120)
    ingest.incident(
        verdict="DISMISSED", site="construction-b", camera="gate", ago_s=1500, reasons=["Bird"]
    )
    login(page, server.url)
    row = page.get_by_test_id("queue-row").first
    expect(row.locator(".qrow-time")).to_have_text("10:38 PM MST")
    row.click()
    expect(page.locator(".detail-meta")).to_contain_text("Started 10:38:00 PM MST")
    page.goto(f"{server.url}/audit")
    first = page.get_by_test_id("audit-row").last
    expect(first.locator("td").first).to_have_text("12/22/2026 5:40:00 AM UTC")
    page.goto(f"{server.url}/results")
    expect(page.get_by_test_id("results-sample")).to_contain_text(
        "Scored 12/22/2026 6:00:00 AM UTC."
    )
    page.goto(f"{server.url}/noise")
    expect(page.get_by_test_id("dismissed-card").first).to_contain_text("10:15 PM MST")
    expect(page.locator("main")).to_contain_text("12/21/2026 5:40 PM – 12/22/2026 5:40 AM UTC")
    for path in BODY_PAGES:
        if path == "/video":
            continue
        page.goto(f"{server.url}{path}")
        page.wait_for_timeout(300)
        text = page.locator("main").inner_text()
        assert not re.search(
            r"\b(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)? (?:[A-Z]{3}|UTC)\b", text
        ), path
        assert not re.search(r"\b20\d\d-\d\d-\d\d\b", text), path


def test_js_time_helpers(page: Page, console_url: str) -> None:
    login(page, console_url)
    f = page.evaluate(
        """() => { const T = window.Wardline.time; return [
          T.format("2026-12-24T05:00:00Z", "America/Chicago"),
          T.format("2026-12-24T06:00:00Z", "America/Chicago"),
          T.format("2026-12-24T18:00:00Z", "America/Chicago"),
          T.format("2026-12-24T05:00:05Z", "America/Chicago", true),
          T.format("2026-12-24T05:00:00Z", null),
          T.format("2026-12-24T05:00:00Z", "Not/AZone"),
          T.format("2026-07-01T03:30:00Z", "America/Chicago"),
          T.format("2026-12-24T15:02:00Z", "America/Chicago"),
          T.date("2026-12-24T05:00:00Z", "America/Chicago"),
          T.date("2026-01-05T12:00:00Z", null),
          T.format("", "UTC"),
        ]; }"""
    )
    assert f == [
        "11:00 PM CST",
        "12:00 AM CST",
        "12:00 PM CST",
        "11:00:05 PM CST",
        "5:00 AM UTC",
        "5:00 AM UTC",
        "10:30 PM CDT",
        "9:02 AM CST",
        "12/23/2026",
        "01/05/2026",
        "–",
    ]


def test_one_page_title_in_the_strip(page: Page, server: LiveServer, ingest: Ingest) -> None:
    support.seed(ingest)
    login(page, server.url)
    titles = {
        "/": "Alerts",
        "/live": "Live cameras",
        "/video": "Live video",
        "/noise": "Noise vs alerts",
        "/audit": "Audit trail",
        "/archive": "Archive",
        "/results": "Demo results",
    }
    for path, title in titles.items():
        page.goto(f"{server.url}{path}")
        h1 = page.locator("h1")
        expect(h1).to_have_count(1)
        expect(page.locator("#status-strip h1")).to_have_text(title)
        assert page.locator(".page-head h1, main h1").count() == 0, path


def test_queue_has_one_live_indicator(page: Page, console_url: str) -> None:
    login(page, console_url)
    assert page.locator(".live-tag").count() == 0
    expect(page.locator("#queue-title")).to_contain_text("Incident queue")
    expect(page.get_by_test_id("live-indicator")).to_have_count(1)


# Words that are uppercase by meaning (verdicts, zone abbreviations), not by styling.
UPPER_OK = {"ALERT", "REVIEW", "DISMISSED", "UTC", "CST", "MST", "EST", "PST", "NVR"}
SCAN_UPPER = """
() => {
  const out = [];
  for (const e of document.querySelectorAll("body *")) {
    if (e.closest(".mono, code, option, select, svg, [hidden]")) continue;
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const s = getComputedStyle(e);
    const track = s.letterSpacing === "normal" ? 0 : parseFloat(s.letterSpacing);
    out.push({ text: e.innerText, transform: s.textTransform, track,
      vchip: !!e.closest(".vchip"),
      cls: e.tagName.toLowerCase() + "." + String(e.className).trim().replace(/\\s+/g, ".") });
  }
  return out;
}
"""


def test_navy_frame_uses_sentence_case(page: Page, server: LiveServer, ingest: Ingest) -> None:
    seed_every_state(server, ingest)
    ingest.incident(verdict="ALERT", camera="yard", demo_time=True)
    login(page, server.url)
    for path in BODY_PAGES:
        open_page(page, server.url, path)
        for item in page.evaluate(SCAN_UPPER):
            if item["vchip"]:
                continue
            words = set(re.findall(r"\b[A-Z]{4,}\b", item["text"]))
            assert words <= UPPER_OK, (path, item)
            assert item["transform"] != "uppercase", (path, item)
            assert item["track"] <= 0.3, (path, item)
    page.goto(server.url)
    offline = page.locator(".site-status .offline").first
    expect(offline).to_have_text("OFFLINE")  # DOM text unchanged
    assert offline.inner_text() == "Offline"
    assert page.get_by_test_id("demo-time").inner_text() == "Demo time"
    assert page.get_by_test_id("live-indicator").inner_text() == "Live"
    page.evaluate("window.Wardline.look.set('control-room')")
    assert offline.inner_text() == "OFFLINE"  # Control room keeps small uppercase labels


@pytest.mark.parametrize("look", LOOKS)
def test_login_is_balanced_and_matches_the_shell(page: Page, console_url: str, look: str) -> None:
    set_look(page, console_url, look)
    page.reload()
    m = page.evaluate(
        """() => { const r = s => document.querySelector(s).getBoundingClientRect();
        const side = r('.login-side'), card = r('.login-card'), mark = r('.login-side .wordmark');
        return { side: side.width, sideH: side.height, cardL: card.left - side.right,
          cardR: innerWidth - card.right, cardT: card.top, cardB: innerHeight - card.bottom,
          markL: mark.left, markT: mark.top, text: document.querySelector('.login-side').innerText,
          doc: document.documentElement.scrollHeight, vh: innerHeight }; }"""
    )
    assert m["side"] == 224, m  # the console's side menu width
    assert m["sideH"] == m["vh"] and m["doc"] <= m["vh"], m
    assert abs(m["cardL"] - m["cardR"]) <= 2, m  # centered in the work area
    assert abs(m["cardT"] - m["cardB"]) <= 80, m
    assert "Monitoring console" in m["text"] and "Support" in m["text"], m
    login(page, console_url)
    shell = page.evaluate(
        """() => { const r = document.querySelector('.side .wordmark').getBoundingClientRect();
        return { markL: r.left, markT: r.top }; }"""
    )
    assert shell == {"markL": m["markL"], "markT": m["markT"]}, (shell, m)


# ---------- R3: Next phase mockup, restyled in both looks --------------------------------------

MOCK_TABS = ["Login", "Users", "Sites", "Zones", "Rules", "Alert routing"]

# Every color the console may paint, resolved in the current look. Custom properties only, plus
# transparent and the white text on the ALERT chip and the danger button.
TOKENS = [
    "bg", "panel", "line", "text", "muted", "accent", "focus", "alert", "review", "ok",
    "bg-2", "panel-2", "panel-3", "line-2", "text-2", "dim", "accent-2", "accent-hover",
    "accent-bg", "on-accent", "alert-strong", "alert-bg", "alert-line", "alert-row",
    "alert-flash", "review-ink", "review-bg", "review-line", "ok-bg", "ok-line", "warn",
    "warn-line", "off", "demo", "field-bg", "field-line", "media-bg", "media-text",
]  # fmt: skip

# Computed colors of the mockup's controls, tables, badges and notes, each checked against the
# token set of the current look. Green is "online" only, so nothing in the mockup may use it.
SCAN_MOCK_COLORS = """
(tokens) => {
  const probe = document.createElement("i");
  document.body.appendChild(probe);
  const allowed = new Map();
  for (const t of tokens) {
    probe.style.color = "var(--" + t + ")";
    allowed.set(getComputedStyle(probe).color, t);
  }
  probe.remove();
  allowed.set("rgba(0, 0, 0, 0)", "transparent");
  allowed.set("rgb(255, 255, 255)", "white");
  const GREEN = new Set(["ok", "ok-bg", "ok-line"]);
  const SEL = "main button, main input, main select, main textarea, main th, main td, " +
    "main .badge, main .vchip, main .chip, main [class*='mock-'], main [class*='zone-'], " +
    "main [class*='cam-'], main [class*='find-'], main label, main legend, main p, main h2, " +
    "main h3, main [role=tab]";
  const name = e => e.tagName.toLowerCase() + (e.id ? "#" + e.id : "") +
    (typeof e.className === "string" && e.className.trim()
      ? "." + e.className.trim().split(/\\s+/).join(".") : "");
  const bad = [];
  let seen = 0;
  for (const e of document.querySelectorAll(SEL)) {
    if (e.closest("[hidden], svg")) continue;
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const s = getComputedStyle(e);
    seen++;
    const props = ["color", "background-color"];
    for (const side of ["top", "right", "bottom", "left"])
      if (parseFloat(s.getPropertyValue("border-" + side + "-width")) > 0)
        props.push("border-" + side + "-color");
    for (const p of props) {
      const v = s.getPropertyValue(p);
      const tok = allowed.get(v);
      if (tok === undefined) bad.push(name(e) + " " + p + " " + v + " is not a token");
      else if (GREEN.has(tok)) bad.push(name(e) + " " + p + " uses green (" + tok + ")");
    }
  }
  return { bad, seen };
}
"""


def mock_tab(page: Page, name: str):  # type: ignore[no-untyped-def]
    return page.locator("#mock-tabs").get_by_role("tab", name=re.compile(f"^{name}"))


def open_mockup_in(page: Page, url: str, look: str) -> None:
    set_look(page, url, look)
    login(page, url)
    page.goto(f"{url}/next-phase")
    expect(page.get_by_text("Next phase — not live").first).to_be_visible()
    assert look_attr(page) == (None if look == "navy" else "control-room")
    page.evaluate("document.fonts.ready.then(() => true)")


def mockup_states(page: Page) -> Iterator[str]:
    """Each tab as Admin with its working states open, then the Supervisor view."""
    for name in MOCK_TABS:
        mock_tab(page, name).click()
        panel = page.locator(f"#panel-{name.lower().replace(' ', '-')}")
        if name == "Login":
            panel.get_by_label("User").fill("anyone")
            panel.get_by_role("button", name="Sign in").click()
        if name == "Users":
            panel.locator("tbody tr").first.get_by_role("button", name="Reset password").click()
        if name == "Sites":
            expect(panel.get_by_test_id("mock-site").first).to_be_visible()
        if name == "Zones":
            panel.get_by_label("Site", exact=True).select_option(label="Construction B")
            box = panel.locator(".zone-overlay").bounding_box()
            assert box is not None
            for fx, fy in [(0.2, 0.2), (0.6, 0.2), (0.6, 0.7)]:
                page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
        if name == "Rules":
            panel.get_by_label("Site", exact=True).select_option(label="Construction B")
        if name == "Alert routing":
            expect(panel.get_by_test_id("mock-route").first).to_be_visible()
        yield name
    # Find cameras: results with one reachable and one failed login.
    mock_tab(page, "Sites").click()
    card = page.get_by_test_id("mock-site").filter(has_text="Warehouse A")
    card.get_by_role("button", name="Find cameras").click()
    expect(card.get_by_role("table", name="Devices found")).to_be_visible()
    card.get_by_label("Select 192.168.10.12").check()
    card.get_by_label("Select 192.168.10.14").check()
    card.get_by_label("Camera login user").fill("viewer")
    card.get_by_label("Camera login password").fill("x")
    card.get_by_role("button", name="Test login").click()
    expect(card).to_contain_text("Login failed")
    yield "Find cameras"
    # An edit row and a delete confirmation.
    mock_tab(page, "Users").click()
    users = page.locator("#panel-users")
    users.get_by_role("button", name="Delete Sam Supervisor").click()
    expect(users.locator(".mock-confirm")).to_be_visible()
    users.get_by_role("button", name="Edit Alex Admin").click()
    expect(users.locator(".mock-edit-row")).to_be_visible()
    yield "Users editing"
    page.get_by_label("Viewing as").select_option("Supervisor")
    yield "Supervisor"


@pytest.mark.parametrize("look", LOOKS)
def test_mockup_colors_are_tokens(page: Page, console_url: str, look: str) -> None:
    open_mockup_in(page, console_url, look)
    for state in mockup_states(page):
        res = page.evaluate(SCAN_MOCK_COLORS, TOKENS)
        assert res["seen"] >= 10, (state, res["seen"])
        assert res["bad"] == [], (state, look)
        if look == "control-room":
            assert page.evaluate(SCAN_COLORS) == [], state


@pytest.mark.parametrize("look", LOOKS)
def test_mockup_meets_contrast(page: Page, console_url: str, look: str) -> None:
    open_mockup_in(page, console_url, look)
    for state in mockup_states(page):
        res = page.evaluate(SCAN_CONTRAST)
        assert res["bad"] == [], (state, look)


def test_mockup_has_no_old_brand_and_navy_sentence_case(page: Page, console_url: str) -> None:
    open_mockup_in(page, console_url, "navy")
    for state in mockup_states(page):
        text = page.locator("html").evaluate(
            """root => root.innerText + " " + [...root.querySelectorAll("*")].flatMap(e =>
              ["aria-label", "title", "alt", "placeholder"].map(a => e.getAttribute(a) || ""))
              .join(" ")"""
        )
        assert "SiteWatch" not in text, state
        for item in page.evaluate(SCAN_UPPER):
            if item["vchip"]:
                continue
            words = set(re.findall(r"\b[A-Z]{4,}\b", item["text"]))
            assert words <= UPPER_OK, (state, item)
            assert item["transform"] != "uppercase", (state, item)
            assert item["track"] <= 0.3, (state, item)


H24 = re.compile(r"\b(?:[01]\d|2[0-3]):[0-5]\d\b")


def test_mockup_times_are_us_12_hour(page: Page, console_url: str) -> None:
    open_mockup_in(page, console_url, "navy")
    for state in mockup_states(page):
        text = page.locator("main").inner_text()
        values = page.locator("main").evaluate(
            """m => [...m.querySelectorAll("input[type=text], input:not([type])")]
              .map(i => i.value).join(" | ")"""
        )
        assert not H24.search(text), (state, H24.findall(text))
        assert not H24.search(values), (state, values)
    mock_tab(page, "Sites").click()
    card = page.get_by_test_id("mock-site").filter(has_text="Construction B")
    expect(card).to_contain_text("6:00 PM – 6:00 AM")
    mock_tab(page, "Rules").click()
    rules = page.locator("#panel-rules")
    rules.get_by_label("Site", exact=True).select_option(label="Construction B")
    clocks = page.evaluate(
        """() => ["00:00", "00:30", "12:00", "18:00", "06:05", "23:59", "", "7pm"]
          .map(window.Wardline.time.clock)"""
    )
    assert clocks == [
        "12:00 AM",
        "12:30 AM",
        "12:00 PM",
        "6:00 PM",
        "6:05 AM",
        "11:59 PM",
        "–",
        "–",
    ]


def test_mockup_title_is_in_the_strip_only(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.goto(f"{console_url}/next-phase")
    expect(page.locator("h1")).to_have_count(1)
    expect(page.locator("#status-strip h1")).to_have_text("Admin and setup")
    assert page.locator(".page-head h1, main h1").count() == 0
    # The role picker sits on the page bar, beside the one-line lead.
    bar = page.locator("main .page-bar")
    expect(bar.get_by_label("Viewing as")).to_be_visible()
    expect(bar.locator(".page-lead")).to_be_visible()


@pytest.mark.parametrize("look", LOOKS)
def test_mockup_layout_is_dense_and_aligned(page: Page, console_url: str, look: str) -> None:
    open_mockup_in(page, console_url, look)
    banner = page.locator(".mockup-banner")
    expect(banner).to_contain_text("Mockup: nothing is saved")
    m = banner.evaluate(
        """b => { const s = getComputedStyle(b); return { h: b.getBoundingClientRect().height,
          left: s.borderLeftColor, style: s.borderTopStyle }; }"""
    )
    warn = page.evaluate(
        """() => { const i = document.createElement('i'); i.style.color = 'var(--warn)';
          document.body.appendChild(i); const c = getComputedStyle(i).color; i.remove();
          return c; }"""
    )
    assert m["left"] == warn and m["h"] <= 56, m  # one line, neutral warn edge, not amber
    # Selected tab: a 2 px underline in the look's accent, not a raised box.
    sel = mock_tab(page, "Login").evaluate(
        """t => { const s = getComputedStyle(t); return { w: s.borderBottomWidth,
          c: s.borderBottomColor, bg: s.backgroundColor }; }"""
    )
    accent = "rgb(31, 95, 191)" if look == "navy" else "rgb(230, 233, 236)"
    assert sel == {"w": "2px", "c": accent, "bg": "rgba(0, 0, 0, 0)"}, sel
    # Forms keep a readable measure instead of stretching across 1920 px.
    login_w = page.locator("#mock-login-user").evaluate("e => e.getBoundingClientRect().width")
    assert login_w <= 400, login_w
    mock_tab(page, "Users").click()
    users = page.locator("#panel-users")
    name_w = users.get_by_label("Name", exact=True).evaluate("e => e.getBoundingClientRect().width")
    assert name_w <= 420, name_w
    # Site lists are plain checkboxes with labels, not toggle pills.
    box = users.get_by_label("Warehouse A")
    expect(box).to_be_visible()
    assert box.evaluate("e => getComputedStyle(e).opacity") == "1"
    # Site cards: the site name is a card heading, the facts one ruled row, ids in mono.
    mock_tab(page, "Sites").click()
    card = page.get_by_test_id("mock-site").filter(has_text="Construction B")
    h2 = card.locator("h2").first.evaluate("e => parseFloat(getComputedStyle(e).fontSize)")
    assert h2 <= 18, h2
    search_w = card.get_by_label("Search cameras").evaluate("e => e.getBoundingClientRect().width")
    assert search_w <= 360, search_w
    mock_tab(page, "Rules").click()
    rules = page.locator("#panel-rules")
    rules.get_by_label("Site", exact=True).select_option(label="Construction B")
    rid = rules.get_by_test_id("rules-table").locator("tbody th").first.locator(".mono")
    expect(rid).to_have_text("CON-01")
    site_w = rules.get_by_label("Site", exact=True).evaluate("e => e.getBoundingClientRect().width")
    assert site_w <= 360, site_w
    # Zones: the frame and the tools sit side by side at 1920 px.
    mock_tab(page, "Zones").click()
    zones = page.locator("#panel-zones")
    frame = zones.get_by_test_id("zone-frame").bounding_box()
    tools = zones.get_by_label("Zone name").bounding_box()
    assert frame and tools and tools["x"] > frame["x"] + frame["width"], (frame, tools)
    assert frame["y"] + frame["height"] <= 1080, frame
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


# ---------- R3 fix round 1: customer copy and counts ------------------------------------------

POC = re.compile(r"proof of concept|\bPoC\b", re.IGNORECASE)


def test_mockup_has_no_proof_of_concept_wording(page: Page, console_url: str) -> None:
    open_mockup_in(page, console_url, "navy")
    banner = page.locator(".mockup-banner")
    expect(banner.locator(".badge-mockup")).to_have_text("Next phase — not live")
    expect(banner.locator("p")).to_have_text(
        "Mockup: nothing is saved, and a reload resets it. "
        "Sites, cameras and rules come from your current setup."
    )
    for state in mockup_states(page):
        text = page.locator("html").evaluate(
            """root => root.innerText + " " + [...root.querySelectorAll("*")].flatMap(e =>
              ["aria-label", "title", "alt", "placeholder"].map(a => e.getAttribute(a) || ""))
              .join(" ")"""
        )
        assert not POC.search(text), (state, POC.findall(text))


def _rule(rid: str, cameras: list[str]) -> dict[str, object]:
    return {
        "id": rid, "description": "", "kind": "alert", "objects": ["person"], "zones": [],
        "cameras": cameras, "min_duration_s": 5, "min_score": 0.5,
        "verdict_on_match": "ALERT", "priority": "high", "schedule": None,
    }  # fmt: skip


COUNT_SEED = {
    "error": None,
    "sites": [
        {
            "site_id": "one", "name": "One Camera", "site_type": "retail",
            "timezone": "America/Chicago", "schedule": [],
            "cameras": [{"name": "solo", "zones": ["door"], "snapshot_incident_id": None}],
            "rules": [_rule("ONE-01", [])],
        },
        {
            "site_id": "three", "name": "Three Cameras", "site_type": "warehouse",
            "timezone": "America/Chicago", "schedule": [],
            "cameras": [
                {"name": n, "zones": ["a", "b"], "snapshot_incident_id": None}
                for n in ("dock_1", "dock_2", "yard")
            ],
            "rules": [_rule("THR-01", []), _rule("THR-02", [])],
        },
        {
            "site_id": "none", "name": "No Cameras", "site_type": "care",
            "timezone": "America/Chicago", "schedule": [], "cameras": [], "rules": [],
        },
    ],
}  # fmt: skip


def test_mockup_counts_are_pluralized(page: Page, console_url: str) -> None:
    page.route("**/api/v1/mockup/setup", lambda route: route.fulfill(json=COUNT_SEED))
    open_mockup_in(page, console_url, "navy")
    plural = page.evaluate(
        """() => { const p = window.SiteWatchMockup.plural;
          return [p(0, "camera"), p(1, "camera"), p(2, "camera"), p(1, "alert route")]; }"""
    )
    assert plural == ["0 cameras", "1 camera", "2 cameras", "1 alert route"]
    mock_tab(page, "Sites").click()
    cards = page.get_by_test_id("mock-site")
    one, three, none = (
        cards.filter(has=page.get_by_role("heading", name=n, exact=True))
        for n in ("One Camera", "Three Cameras", "No Cameras")
    )
    expect(one.locator(".mock-search p")).to_have_text("Showing 1 of 1 camera")
    expect(three.locator(".mock-search p")).to_have_text("Showing 3 of 3 cameras")
    expect(none.locator(".mock-search p")).to_have_text("0 cameras")
    three.get_by_label("Search cameras").fill("dock")
    expect(three.locator(".mock-search p")).to_have_text("Showing 2 of 3 cameras")
    three.get_by_label("Search cameras").fill("yard")
    expect(three.locator(".mock-search p")).to_have_text("Showing 1 of 3 cameras")
    one.get_by_label("Search cameras").fill("nothing")
    expect(one.locator(".mock-search p")).to_have_text("Showing 0 of 1 camera")
    # Delete warnings count zones, rules and routes the same way.
    one.get_by_role("button", name="Delete One Camera").click()
    expect(one.locator(".mock-warning")).to_have_text(
        "Deleting One Camera also removes its 1 zone, 1 rule and 0 alert routes from this view."
    )
    one.get_by_role("button", name="Cancel").click()
    three.get_by_role("button", name="Delete Three Cameras").click()
    expect(three.locator(".mock-warning")).to_contain_text("its 6 zones, 2 rules and 0 alert")
    three.get_by_role("button", name="Cancel").click()
    # The camera list in the site editor.
    none.get_by_role("button", name="Edit No Cameras").click()
    editor = none.locator(".cam-editor")
    expect(editor.locator(".mock-search p")).to_have_text("0 cameras")
    editor.get_by_label("Add camera", exact=True).fill("first_cam")
    editor.get_by_role("button", name="Add camera").click()
    expect(editor.locator(".mock-search p")).to_have_text("Showing 1 of 1 camera")
    none.get_by_role("button", name="Cancel", exact=True).click()
    one.get_by_role("button", name="Edit One Camera").click()
    editor = one.locator(".cam-editor")
    editor.get_by_role("button", name="Remove camera solo").click()
    expect(editor.locator(".mock-warning")).to_have_text(
        "Removing solo also removes its 1 zone from this view."
    )
