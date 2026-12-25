"""Capture 1920x1080 screenshots of every Wardline console page, in both looks.

    uv run python -m tests.e2e.capture_screens <output-dir>

Starts a throwaway console (temp dir, a free local port), seeds a clean, realistic night through
the real ingest API, renders synthetic CCTV pictures with Chromium, signs in and writes
`<page>-navy.png` and `<page>-control-room.png` for: login, alerts (plus new alert, false alarm,
escalated and recently handled), live cameras, live video, noise, results, audit, each next-phase
tab, and the Archive (month view and one day with an incident open).
Nothing touches data/, .env, Docker or the demo stack's ports.

The Archive's December is seeded through the repository: incidents received and handled on
earlier nights (the fake clock is set back for each, so every time stays true), then moved by one
real archive pass. The night's incidents are handled minutes before their screenshots, well
inside the live window, so they stay on the Alerts page under Recently handled.

The data is this script's own: no e2e test fixtures (they carry XSS probe strings), and every
page's visible text is checked for markup or test residue before its screenshot is kept.
Results is captured in its true state: no labeled footage has been scored, so the page says
"No scoring report yet". This script never writes a scoring report or any other figure that
was not measured.
Chromium here cannot play H.264, so Live video is captured in its designed "Connecting…" state.
"""

import json
import random
import re
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
import yaml
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

from sitewatch.console.archive import ArchiveMover
from sitewatch.console.db import Outcome, Repository
from sitewatch.contracts import Verdict
from tests.e2e.support import (
    ENRICHER_KEY,
    OPERATOR_PASSWORD,
    OPERATOR_USER,
    REPO_ROOT,
    SITES,
    Ingest,
    LiveServer,
    live_server,
    site_key,
)

LOOKS = ("navy", "control-room")
LOOK_KEY = "wardline.look"
# The demo stack (and a 24-hour soak) own these: the capture server must never use them.
RESERVED_PORTS = {8080, 8971, 2586, 8090}
# Visible text that would give away test data or broken escaping.
RESIDUE = re.compile(r"<|\bscript\b|fa-|e2e-|stacktest", re.IGNORECASE)
REST = (1910, 1075)  # where the pointer waits, so no hover state shows in a screenshot
# What each screenshot showed, keyed "<page>-<look>" (read by tests/e2e/test_capture_screens.py).
FACTS: dict[str, dict[str, Any]] = {}
FACTS_JS = """() => {
  const q = s => document.querySelector(s);
  const inView = s => { const e = q(s); if (!e) return false; const r = e.getBoundingClientRect();
    return r.top >= 0 && r.bottom <= innerHeight && r.height > 0; };
  return {
    text: document.body.innerText,
    values: [...document.querySelectorAll("input, textarea")].map(e => e.value).join(" "),
    detail: q("#detail") ? q("#detail").innerText : "",
    audit: [...document.querySelectorAll("[data-testid=audit-row]")]
      .map(r => r.innerText.replace(/\\s+/g, " ").trim()),
    results_empty: !!q("[data-testid=results-empty]"),
    scorecard: !!q("[data-testid=results-sample]") || !!q("[data-testid^=target-]"),
    config_error: !!q(".config-error"),
    handled: [...document.querySelectorAll("[data-testid=handled-row]")]
      .map(r => r.innerText.replace(/\\s+/g, " ").trim()),
    badges: document.querySelectorAll("#calendar .vchip").length,
    archive_banner: !!q("#archive-banner") && !q("#archive-banner").hidden,
    day_rows: document.querySelectorAll("[data-testid=day-row]").length,
    archive_detail: q("#archive-detail") ? q("#archive-detail").innerText : "",
    buttons: [...document.querySelectorAll("button")].filter(b => b.offsetParent)
      .map(b => b.innerText.trim()),
    banner_in_view: inView(".mockup-banner"),
    find_status_in_view: inView(".find-status.is-failed"),
  };
}"""

# A synthetic night-time CCTV frame drawn on a canvas, with the detector's bounding box.
FRAME_HTML = """<!DOCTYPE html><html><body style="margin:0;background:#000">
<canvas id="c" width="1280" height="720"></canvas>
<script>
const p = %(params)s;
const c = document.getElementById('c'), g = c.getContext('2d');
let seed = p.seed;
const rnd = () => ((seed = (seed * 16807) %% 2147483647) / 2147483647);
const sky = g.createLinearGradient(0, 0, 0, 720);
sky.addColorStop(0, '#0d1513'); sky.addColorStop(0.45, '#17211d'); sky.addColorStop(1, '#262f29');
g.fillStyle = sky; g.fillRect(0, 0, 1280, 720);
// ground and a lit area
const lamp = g.createRadialGradient(p.lampX, 300, 10, p.lampX, 300, 520);
lamp.addColorStop(0, 'rgba(210,220,190,0.28)'); lamp.addColorStop(1, 'rgba(0,0,0,0)');
g.fillStyle = lamp; g.fillRect(0, 0, 1280, 720);
g.fillStyle = '#1d2621'; g.fillRect(0, 430, 1280, 290);
// buildings / containers
g.fillStyle = '#121a17';
for (const b of p.blocks) g.fillRect(b[0], b[1], b[2], b[3]);
// fence
g.strokeStyle = 'rgba(160,175,160,0.35)'; g.lineWidth = 2;
for (let x = 0; x < 1280; x += 46) {
  g.beginPath(); g.moveTo(x, 330); g.lineTo(x + 10, 470); g.stroke();
}
g.beginPath(); g.moveTo(0, 335); g.lineTo(1280, 318); g.stroke();
g.beginPath(); g.moveTo(0, 465); g.lineTo(1280, 450); g.stroke();
// subject
g.fillStyle = '#0a0d0c';
if (p.kind === 'person') {
  const x = p.box[0] + p.box[2] / 2, y = p.box[1];
  g.beginPath(); g.arc(x, y + 22, 18, 0, 7); g.fill();
  g.fillRect(x - 24, y + 42, 48, 92);
  g.fillRect(x - 22, y + 132, 18, 88); g.fillRect(x + 4, y + 132, 18, 88);
} else if (p.kind === 'car') {
  g.fillRect(p.box[0] + 10, p.box[1] + 40, p.box[2] - 20, p.box[3] - 70);
  g.fillRect(p.box[0] + 60, p.box[1] + 5, p.box[2] - 140, 50);
  g.fillStyle = 'rgba(255,240,200,0.8)'; g.fillRect(p.box[0] + 14, p.box[1] + 60, 30, 12);
} else if (p.kind === 'glare') {
  // a passing car's headlights on the entrance glass: two blooms and a reflected streak
  for (const hx of [p.box[0] + 50, p.box[0] + p.box[2] - 50]) {
    const hy = p.box[1] + 70, h = g.createRadialGradient(hx, hy, 4, hx, hy, 190);
    h.addColorStop(0, 'rgba(255,250,232,0.95)'); h.addColorStop(0.12, 'rgba(255,242,205,0.6)');
    h.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = h; g.fillRect(hx - 190, hy - 190, 380, 380);
  }
  g.fillStyle = 'rgba(255,245,215,0.16)';
  g.fillRect(p.box[0] - 80, p.box[1] + 62, p.box[2] + 160, 14);
} else if (p.kind === 'bird') {
  g.beginPath(); g.ellipse(p.box[0] + 40, p.box[1] + 30, 34, 12, 0, 0, 7); g.fill();
  g.beginPath(); g.moveTo(p.box[0] + 30, p.box[1] + 24); g.lineTo(p.box[0] + 8, p.box[1]);
  g.lineTo(p.box[0] + 52, p.box[1] + 20); g.fill();
}
// sensor noise
const img = g.getImageData(0, 0, 1280, 720), d = img.data;
for (let i = 0; i < d.length; i += 4) {
  const n = (rnd() - 0.5) * 26; d[i] += n; d[i+1] += n; d[i+2] += n;
}
g.putImageData(img, 0, 0);
// bounding box (as Frigate draws it with bbox=1); live pictures have none
if (p.label) {
  g.strokeStyle = p.boxColor; g.lineWidth = 4; g.strokeRect(p.box[0], p.box[1], p.box[2], p.box[3]);
  g.fillStyle = p.boxColor; g.fillRect(p.box[0] - 2, p.box[1] - 30, 150, 30);
  g.fillStyle = '#000'; g.font = 'bold 20px Consolas, monospace';
  g.fillText(p.label, p.box[0] + 6, p.box[1] - 8);
}
// camera's own on-screen label, top left
g.fillStyle = 'rgba(255,255,255,0.85)'; g.font = '24px Consolas, monospace';
g.fillText(p.osd, 24, 40);
</script></body></html>"""


def snapshot(browser: Browser, **params: object) -> bytes:
    defaults: dict[str, object] = {
        "seed": 7,
        "lampX": 900,
        "blocks": [[80, 220, 300, 220], [760, 250, 380, 190]],
        "boxColor": "#ff3b30",
        "kind": "none",
        "box": [0, 0, 0, 0],
        "label": "",
    }
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    page.set_content(FRAME_HTML % {"params": json.dumps({**defaults, **params})})
    data = page.locator("#c").screenshot(type="jpeg", quality=82)
    page.close()
    return data


class Ids:
    """Incident ids as site agents make them (UUID4), repeatable from run to run."""

    def __init__(self) -> None:
        self._rnd = random.Random(20261222)

    def __call__(self) -> str:
        return str(uuid.UUID(int=self._rnd.getrandbits(128), version=4))


OSD = {
    "construction-b": "CONSTRUCTION B",
    "warehouse-a": "WAREHOUSE A",
    "retail-c": "RETAIL C",
}

# The cameras every page shows. The four the demo configuration has keep their names
# (con_yard, wh_dock, ret_entrance, care_exit); the others follow the same pattern. The
# setup mockup reads a capture-only copy of config/sites with exactly these cameras, so the
# mockup and the live pages agree. The real configuration is not changed.
SETUP_CAMERAS: dict[str, list[tuple[str, list[str]]]] = {
    "construction-b": [("con_yard", ["perimeter", "equipment_yard"]), ("con_gate", ["perimeter"])],
    "warehouse-a": [("wh_dock", ["loading_dock"]), ("wh_door", ["door"]),
                    ("wh_yard", ["trailer_yard"])],
    "retail-c": [("ret_entrance", ["entrance", "inside"]), ("ret_rear", ["rear_door"])],
    "care-d": [("care_exit", ["exit_door"])],
}  # fmt: skip
# Site boxes reporting at capture time. Care D has no site box in the demo; Retail C's rear
# camera is down, so the Sites panel shows "Partly online". No configuration error.
HEARTBEATS = {
    "warehouse-a": {"wh_dock": "online", "wh_door": "online", "wh_yard": "online"},
    "construction-b": {"con_yard": "online", "con_gate": "online"},
    "retail-c": {"ret_entrance": "online", "ret_rear": "offline"},
}


def write_setup_sites(root: Path) -> Path:
    """config/sites with the capture's cameras, for the setup mockup only."""
    out = root / "setup-sites"
    out.mkdir()
    for src in sorted((REPO_ROOT / "config" / "sites").glob("*.yaml")):
        site = yaml.safe_load(src.read_text(encoding="utf-8"))
        site["cameras"] = [{"name": n, "zones": z} for n, z in SETUP_CAMERAS[site["site_id"]]]
        (out / src.name).write_text(yaml.safe_dump(site, sort_keys=False), encoding="utf-8")
    return out


def beat(ingest: Ingest) -> None:
    for site, cams in HEARTBEATS.items():
        ingest.heartbeat(site, cams)


@dataclass
class Night:
    yard: str  # Construction B's person ALERT (gets the AI description)
    door: str
    false_alarm: str  # Retail C's low-confidence REVIEW: headlight glare, nobody on camera
    subjects: dict[str, str] = field(default_factory=dict)  # incident id -> what its picture shows


def seed_night(ingest: Ingest, browser: Browser, new_id: Ids) -> Night:
    """Three reporting sites after hours: two ALERTs, two REVIEWs, four dismissed."""
    subjects: dict[str, str] = {}

    def incident(**kw: Any) -> str:
        return ingest.incident(new_id(), **kw)

    def picture(iid: str, site: str, kind: str, **kw: Any) -> None:
        subjects[iid] = kind
        ingest.media(iid, "snapshot", snapshot(browser, kind=kind, **kw), site=site)

    ingest.step_s = 19
    for site, cam, n in [
        ("construction-b", "con_yard", 140),
        ("construction-b", "con_gate", 96),
        ("warehouse-a", "wh_dock", 88),
        ("warehouse-a", "wh_yard", 41),
        ("retail-c", "ret_entrance", 47),
    ]:
        ingest.motion(site, cam, n, every_s=37)
    yard = incident(
        site="construction-b",
        camera="con_yard",
        verdict="ALERT",
        ago_s=95,
        duration_s=12,
        rule_ids=["CON-01"],
        reasons=["person in equipment yard after hours", "in zone equipment_yard for 12 s"],
        top_score=0.91,
    )
    picture(yard, "construction-b", "person", box=[560, 250, 110, 240], label="person 91%",
            osd="CONSTRUCTION B  con_yard")  # fmt: skip
    door = incident(
        site="warehouse-a",
        camera="wh_door",
        verdict="ALERT",
        ago_s=760,
        duration_s=21,
        rule_ids=["WH-01"],
        reasons=["person at door after hours"],
        top_score=0.88,
    )
    picture(door, "warehouse-a", "person", seed=11, box=[300, 240, 110, 240], label="person 88%",
            osd="WAREHOUSE A  wh_door", lampX=380)  # fmt: skip
    glare = incident(
        site="retail-c",
        camera="ret_entrance",
        verdict="REVIEW",
        ago_s=330,
        duration_s=3,
        rule_ids=[],
        reasons=["possible person, low confidence"],
        top_score=0.62,
    )
    picture(glare, "retail-c", "glare", seed=29, box=[470, 300, 300, 170], label="person 62%",
            boxColor="#ffcc00", osd="RETAIL C  ret_entrance", lampX=520)  # fmt: skip
    incident(
        site="warehouse-a",
        camera="wh_dock",
        verdict="REVIEW",
        ago_s=1300,
        duration_s=7,
        rule_ids=[],
        reasons=["person, no matching rule"],
        top_score=0.71,
    )
    for i, (site, cam, label, reason, kind, box) in enumerate(
        [
            ("construction-b", "con_gate", "bird", "Bird", "bird", [700, 200, 90, 60]),
            ("retail-c", "ret_entrance", "car", "Car parked, not in a monitored zone", "car",
             [420, 380, 420, 190]),
            ("construction-b", "con_yard", "cat", "Animal (cat), not a person", "bird",
             [880, 520, 90, 60]),
            ("warehouse-a", "wh_dock", "person",
             "Allowed: staffed shift 10:00\u00a0PM – 6:00\u00a0AM (dock crew)", "person",
             [640, 250, 110, 240]),
        ]
    ):  # fmt: skip
        iid = incident(
            site=site,
            camera=cam,
            verdict="DISMISSED",
            ago_s=1800 + i * 900,
            labels=[label],
            reasons=[reason],
            rule_ids=[],
            top_score=0.7 + i * 0.05,
        )
        picture(iid, site, kind, seed=20 + i, box=box, label=f"{label} {70 + i * 5}%",
                osd=f"{OSD[site]}  {cam}", boxColor="#8e8e93")  # fmt: skip
    # Last night's clean frame from Warehouse A's yard camera, for the Zones mockup tab (the
    # newest snapshot per camera is used). It is older than the 12-hour window, so it shows on
    # no other page but the audit trail.
    older = incident(
        site="warehouse-a",
        camera="wh_yard",
        verdict="DISMISSED",
        ago_s=26 * 3600,
        labels=["person"],
        reasons=["outside monitoring schedule"],
        rule_ids=[],
        top_score=0.74,
    )
    picture(older, "warehouse-a", "none", seed=23, osd="WAREHOUSE A  wh_yard", lampX=1000)
    ingest.step_s = 0
    beat(ingest)  # last, so every reporting site is online at the (advanced) fake time
    return Night(yard=yard, door=door, false_alarm=glare, subjects=subjects)


LIVE_CAMERAS = [
    ("construction-b", "con_yard", 7, 900),
    ("construction-b", "con_gate", 12, 420),
    ("warehouse-a", "wh_dock", 17, 640),
    ("warehouse-a", "wh_door", 11, 380),
    ("warehouse-a", "wh_yard", 23, 1000),
    ("retail-c", "ret_entrance", 29, 520),
]


def put_live_pictures(url: str, frames: dict[tuple[str, str], bytes]) -> None:
    for (site, cam), data in frames.items():
        httpx.put(
            f"{url}/api/v1/ingest/live/{cam}",
            content=data,
            headers={"X-Site-Key": site_key(site), "Content-Type": "image/jpeg"},
        ).raise_for_status()


def live_frames(browser: Browser) -> dict[tuple[str, str], bytes]:
    return {
        (site, cam): snapshot(browser, seed=seed, lampX=lamp, osd=f"{OSD[site]}  {cam}")
        for site, cam, seed, lamp in LIVE_CAMERAS
    }


def clean(page: Page, name: str) -> None:
    """Refuse a screenshot whose visible text shows markup or test residue."""
    text = page.evaluate(
        """() => document.body.innerText + " " + [...document.querySelectorAll(
          "input, textarea")].map(e => e.value).join(" ")"""
    )
    hits = sorted({m.group(0) for m in RESIDUE.finditer(text)})
    if hits:
        raise AssertionError(f"{name}: visible text contains {hits}")


def shot(page: Page, out: Path, name: str, look: str) -> None:
    page.mouse.move(*REST)
    page.evaluate("document.fonts.ready.then(() => true)")
    clean(page, name)
    FACTS[f"{name}-{look}"] = page.evaluate(FACTS_JS)
    page.screenshot(path=str(out / f"{name}-{look}.png"))


def login(page: Page, url: str) -> None:
    page.goto(f"{url}/login")
    page.get_by_label("Username").fill(OPERATOR_USER)
    page.get_by_label("Password").fill(OPERATOR_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_test_id("live-indicator")).to_have_text("LIVE")


class Pacer:
    """Moves the fake clock between guard actions, as a person would take time over them."""

    def __init__(self, srv: LiveServer, ingest: Ingest) -> None:
        self._srv, self._ingest = srv, ingest

    def __call__(self, seconds: float) -> None:
        self._srv.clock.advance(seconds)
        beat(self._ingest)  # site boxes keep reporting meanwhile


def capture_alerts(page: Page, ingest: Ingest, new_id: Ids, pace: Pacer, out: Path,
                   look: str) -> None:  # fmt: skip
    rows = page.get_by_test_id("queue-row")
    rows.first.click()
    expect(page.get_by_role("button", name="Acknowledge")).to_be_visible()
    page.wait_for_timeout(400)
    shot(page, out, "alerts", look)
    pace(55)
    # A false alarm only where the picture shows nobody: Retail C's headlight-glare REVIEW.
    rows.filter(has_text="Retail C").click()
    expect(page.get_by_test_id("detail")).to_contain_text("possible person, low confidence")
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("lights/shadows")
    page.get_by_label("Details (optional)").fill(
        "Headlight glare on the entrance glass from a passing car; nobody on camera."
    )
    page.wait_for_timeout(300)
    shot(page, out, "alerts-false-alarm", look)
    page.get_by_role("button", name="Cancel").click()
    pace(70)
    # A new ALERT arriving live, captured mid-flash.
    ingest.incident(
        new_id(),
        site="warehouse-a",
        camera="wh_yard",
        verdict="ALERT",
        ago_s=4,
        rule_ids=["WH-01"],
        reasons=["person in yard after hours"],
        top_score=0.84,
    )
    expect(rows).to_have_count(5)
    page.wait_for_timeout(250)
    shot(page, out, "alerts-new-alert", look)
    pace(45)
    rows.filter(has_text="Construction B").click()
    page.get_by_role("button", name="Escalate").click()
    page.get_by_label("Note").fill("Called site supervisor; police requested.")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("Escalated")
    expect(page.get_by_test_id("escalated-row")).to_have_count(1)
    page.wait_for_timeout(300)
    shot(page, out, "alerts-escalated", look)
    # Recently handled: acknowledged and false-alarm incidents stay in view, read-only, until
    # their site's window has passed. Both were handled just now, well inside the window.
    pace(50)
    rows.filter(has_text="wh_door").click()
    page.get_by_role("button", name="Acknowledge").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("Acknowledged")
    pace(65)
    rows.filter(has_text="Retail C").click()
    expect(page.get_by_test_id("detail")).to_contain_text("possible person, low confidence")
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("lights/shadows")
    page.get_by_label("Details (optional)").fill(
        "Headlight glare on the entrance glass from a passing car; nobody on camera."
    )
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("False alarm recorded")
    expect(page.get_by_test_id("handled-row")).to_have_count(2)
    expect(page.get_by_role("button", name="Acknowledge")).to_be_hidden()
    page.wait_for_timeout(300)
    shot(page, out, "alerts-recently-handled", look)


def capture_live(page: Page, srv: LiveServer, frames: dict[tuple[str, str], bytes],
                 out: Path, look: str) -> None:  # fmt: skip
    put_live_pictures(srv.url, frames)
    page.goto(f"{srv.url}/live")
    tiles = page.get_by_test_id("live-tile")
    expect(tiles).to_have_count(7)
    for i in range(7):
        expect(tiles.nth(i).get_by_test_id("live-status")).not_to_have_text("No live picture yet")
    page.wait_for_function(
        "() => [...document.querySelectorAll('.live-tile.has-picture img.live-img')]"
        ".every(i => i.complete && i.naturalWidth > 0)"
    )
    shot(page, out, "live-cameras", look)
    # Live video: the relay is reachable but Chromium cannot decode H.264, so the stream
    # requests are held and the tiles show their designed Connecting state (no fake playback).
    page.route("**/api/v1/video/config", lambda r: r.fulfill(json={"enabled": True}))
    held: list[Route] = []
    page.route(re.compile(r"/api/v1/video/[^/]+/[^/?]+\.mp4"), held.append)
    page.goto(f"{srv.url}/video#site=warehouse-a")
    expect(page.get_by_test_id("video-tile")).to_have_count(3)
    expect(page.get_by_test_id("video-status").first).to_have_text("Connecting\u2026")
    page.wait_for_timeout(300)
    shot(page, out, "live-video", look)
    for route in held:  # release the held stream requests before leaving the page
        route.abort()
    page.unroute_all()


def capture_next_phase(page: Page, url: str, out: Path, look: str) -> None:
    """One screenshot per mockup tab (as Admin), plus Find cameras after a login test."""
    page.goto(f"{url}/next-phase")
    page.wait_for_load_state("networkidle")
    tabs = page.locator("#mock-tabs")
    for name in ["Login", "Users", "Sites", "Zones", "Rules", "Alert routing"]:
        tabs.get_by_role("tab", name=re.compile(f"^{name}")).click()
        panel = page.locator(f"#panel-{name.lower().replace(' ', '-')}")
        if name == "Login":
            panel.get_by_label("Username").fill("alex.morgan")
            panel.get_by_label("Password").fill("not-a-real-password")
            panel.get_by_role("button", name="Sign in").click()
        if name == "Zones":
            panel.get_by_label("Site", exact=True).select_option(label="Warehouse A")
            panel.get_by_label("Camera", exact=True).select_option("wh_yard")
            expect(panel.locator(".zone-stage img")).to_be_visible()
            page.wait_for_function(
                "() => { const i = document.querySelector('#panel-zones .zone-stage img');"
                " return i && i.complete && i.naturalWidth > 0; }"
            )
            box = panel.locator(".zone-overlay").bounding_box()
            assert box is not None
            for fx, fy in [(0.18, 0.62), (0.52, 0.6), (0.6, 0.92), (0.12, 0.95)]:
                page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
            panel.get_by_label("Zone name").fill("fence_line")
        if name == "Rules":
            panel.get_by_label("Site", exact=True).select_option(label="Construction B")
        shot(page, out, f"next-phase-{name.lower().replace(' ', '-')}", look)
    tabs.get_by_role("tab", name=re.compile("^Sites")).click()
    # Care D, the first card: its scan results fit under the "not live" banner without scrolling.
    card = page.get_by_test_id("mock-site").filter(has_text="Care D")
    card.get_by_role("button", name="Find cameras").click()
    expect(card.get_by_role("table", name="Devices found")).to_be_visible()
    card.get_by_label("Select 192.168.10.12").check()
    card.get_by_label("Select 192.168.10.13").check()
    card.get_by_label("Select 192.168.10.14").check()
    card.get_by_label("Name for 192.168.10.12").fill("care_garden")
    card.get_by_label("Name for 192.168.10.13").fill("care_hall")
    card.get_by_label("Camera login user").fill("viewer")
    card.get_by_label("Camera login password").fill("not-a-real-password")
    card.get_by_role("button", name="Test login").click()
    expect(card.locator(".find-status.is-failed")).to_have_text("Login failed")
    page.evaluate("window.scrollTo(0, 0)")  # the "not live" banner stays in the picture
    shot(page, out, "next-phase-find-cameras", look)


# Earlier nights in December, for the Archive: (site-local day, local time, site, camera, verdict,
# rule ids, reasons, picture, handling). Handling: "ack", "esc" (escalated, then acknowledged)
# or a false-alarm reason; DISMISSED incidents close themselves on arrival. Every one was handled
# more than a day before the capture's "now", so one archive pass moves them all. Warehouse A's
# yard camera stays out: the Zones mockup uses its newest live-page frame.
ZONES = {sid: tz for sid, _name, _type, tz in SITES}
ARCHIVE_DAY = "2026-12-12"  # the day the archive-day screenshot opens
ARCHIVE_OPEN = ("construction-b", "con_yard", "21:14:08")  # the incident it opens
PERSON = {"kind": "person", "box": [560, 250, 110, 240]}
ARCHIVE_NIGHTS: list[tuple[str, str, str, str, str, list[str], list[str], dict[str, Any], str]] = [
    ("2026-12-01", "22:41:37", "warehouse-a", "wh_door", "ALERT", ["WH-03"],
     ["person lingering at door after hours"], PERSON, "ack"),
    ("2026-12-02", "23:05:12", "retail-c", "ret_entrance", "REVIEW", [],
     ["possible person, low confidence"], {"kind": "glare", "box": [470, 300, 300, 170]},
     "lights/shadows"),
    ("2026-12-03", "20:18:54", "construction-b", "con_gate", "REVIEW", [],
     ["person, no matching rule"], PERSON, "authorized person"),
    ("2026-12-05", "01:52:20", "construction-b", "con_yard", "ALERT", ["CON-02"],
     ["vehicle in equipment yard after hours"], {"kind": "car", "box": [420, 380, 420, 190]},
     "esc"),
    ("2026-12-06", "22:07:45", "warehouse-a", "wh_dock", "REVIEW", [],
     ["person, no matching rule"], PERSON, "authorized person"),
    ("2026-12-08", "23:33:02", "retail-c", "ret_rear", "ALERT", ["RET-01"],
     ["person inside the store after close"], PERSON, "ack"),
    ("2026-12-09", "21:26:31", "construction-b", "con_yard", "REVIEW", [],
     ["possible person, low confidence"], {"kind": "bird", "box": [700, 200, 90, 60]},
     "animal"),
    ("2026-12-10", "02:15:49", "warehouse-a", "wh_door", "ALERT", ["WH-01"],
     ["person on site after hours"], PERSON, "ack"),
    ("2026-12-10", "19:58:16", "retail-c", "ret_entrance", "DISMISSED", [],
     ["Car parked, not in a monitored zone"], {"kind": "car", "box": [420, 380, 420, 190]}, ""),
    ("2026-12-12", "21:14:08", "construction-b", "con_yard", "ALERT", ["CON-01"],
     ["person in equipment yard after hours", "in zone equipment_yard for 9 s"], PERSON, "esc"),
    ("2026-12-12", "22:02:37", "warehouse-a", "wh_dock", "REVIEW", [],
     ["person, no matching rule"], PERSON, "authorized person"),
    ("2026-12-12", "22:31:05", "warehouse-a", "wh_door", "ALERT", ["WH-03"],
     ["person lingering at door after hours"], PERSON, "ack"),
    ("2026-12-12", "23:47:51", "retail-c", "ret_entrance", "REVIEW", [],
     ["possible person, low confidence"], {"kind": "glare", "box": [470, 300, 300, 170]},
     "lights/shadows"),
    ("2026-12-12", "20:40:22", "construction-b", "con_gate", "DISMISSED", [],
     ["Animal (cat), not a person"], {"kind": "bird", "box": [880, 520, 90, 60]}, ""),
    ("2026-12-14", "00:38:44", "construction-b", "con_gate", "ALERT", ["CON-01"],
     ["person in perimeter after hours"], PERSON, "ack"),
    ("2026-12-15", "22:12:09", "warehouse-a", "wh_dock", "ALERT", ["WH-02"],
     ["vehicle at the loading dock"], {"kind": "car", "box": [420, 380, 420, 190]}, "ack"),
    ("2026-12-16", "23:19:40", "retail-c", "ret_entrance", "REVIEW", [],
     ["possible person, low confidence"], PERSON, "other"),
    ("2026-12-17", "20:51:13", "construction-b", "con_yard", "ALERT", ["CON-01"],
     ["person in equipment yard after hours"], PERSON, "esc"),
    ("2026-12-18", "03:04:27", "warehouse-a", "wh_door", "REVIEW", [],
     ["person, no matching rule"], {"kind": "bird", "box": [700, 200, 90, 60]}, "animal"),
    ("2026-12-19", "21:45:56", "retail-c", "ret_rear", "ALERT", ["RET-01"],
     ["person inside the store after close"], PERSON, "ack"),
]  # fmt: skip
ESCALATION_NOTE = "Called site supervisor; patrol checked the yard and found it clear."


@dataclass
class Archived:
    ids: list[str]
    opened: str  # the incident the archive-day screenshot opens


def _set_clock(srv: LiveServer, when: datetime) -> None:
    srv.clock._now = when  # pyright: ignore[reportPrivateUsage]  # the fake clock goes back


def _act(srv: LiveServer, iid: str, seen: Verdict, after_s: float, action: str, status: str,
         note: str = "", reason: str | None = None) -> None:  # fmt: skip
    """A guard action through the repository, `after_s` seconds after the last one."""
    _set_clock(srv, srv.clock.now() + timedelta(seconds=after_s))
    repo: Repository = srv.app.state.repo
    outcome, _ = repo.apply_guard_action(
        iid, action=action, new_status=status, actor=OPERATOR_USER, note=note, reason=reason,
        seen_verdict=seen,
    )  # fmt: skip
    assert outcome is Outcome.OK, (iid, action, outcome)


def seed_archive(srv: LiveServer, ingest: Ingest, browser: Browser, new_id: Ids) -> Archived:
    """Earlier December nights, received and handled at their own times, then archived by one
    real archive pass. The fake clock returns to where it was."""
    start = srv.clock.now()
    events: list[tuple[datetime, tuple[Any, ...]]] = []
    for row in ARCHIVE_NIGHTS:
        day, at, site = row[0], row[1], row[2]
        local = datetime.fromisoformat(f"{day}T{at}").replace(tzinfo=ZoneInfo(ZONES[site]))
        events.append((local.astimezone(UTC), row))
    events.sort(key=lambda e: e[0])
    ids: list[str] = []
    opened = ""
    for i, (when, (_day, at, site, cam, verdict, rules, reasons, pic, how)) in enumerate(events):
        duration = 9 + i % 5
        _set_clock(srv, when + timedelta(seconds=duration + 3))  # received as the event ends
        iid = ingest.incident(
            new_id(),
            site=site,
            camera=cam,
            verdict=verdict,
            ago_s=duration + 3,
            duration_s=duration,
            rule_ids=rules,
            reasons=reasons,
            labels=["car" if pic["kind"] == "car" else "person"],
            top_score=0.9 if verdict == "ALERT" else 0.64,
        )
        ids.append(iid)
        if (site, cam, at) == ARCHIVE_OPEN:
            opened = iid
        label = ("car" if pic["kind"] == "car" else "person") + (" 90%" if verdict == "ALERT"
                                                                  else " 64%")  # fmt: skip
        color = {"ALERT": "#ff3b30", "REVIEW": "#ffcc00"}.get(verdict, "#8e8e93")
        ingest.media(iid, "snapshot", snapshot(browser, seed=40 + i, kind=pic["kind"],
                     box=pic["box"], label=label, boxColor=color, lampX=300 + 60 * i % 800,
                     osd=f"{OSD[site]}  {cam}"), site=site)  # fmt: skip
        if verdict == "DISMISSED":
            continue
        seen = Verdict(verdict)
        if how == "esc":
            _act(srv, iid, seen, 140, "escalate", "escalated", note=ESCALATION_NOTE)
            _act(srv, iid, seen, 1460, "acknowledge", "acknowledged")
        elif how == "ack":
            _act(srv, iid, seen, 95, "acknowledge", "acknowledged")
        else:
            _act(srv, iid, seen, 80, "false_alarm", "false_alarm", reason=how)
    _set_clock(srv, start)
    mover: ArchiveMover = srv.app.state.archive
    result = mover.run_pass()
    assert (result.moved, result.failed) == (len(ids), 0), result
    assert opened
    return Archived(ids=ids, opened=opened)


def capture_archive(page: Page, url: str, archived: Archived, out: Path, look: str) -> None:
    """The Archive in Month view, then one day with an archived incident open (read-only)."""
    page.goto(f"{url}/archive")
    expect(page.get_by_role("button", name="Month", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#calendar .vchip").first).to_be_visible()
    expect(page.get_by_test_id("space-used")).not_to_have_text("Space used: –")
    page.wait_for_load_state("networkidle")
    shot(page, out, "archive-month", look)
    page.locator(f'#calendar [data-day="{ARCHIVE_DAY}"]').click()
    rows = page.get_by_test_id("day-row")
    expect(rows).to_have_count(4)
    rows.filter(has_text="con_yard").click()
    detail = page.get_by_test_id("archive-detail")
    expect(detail).to_contain_text(archived.opened)
    expect(detail).to_contain_text("Download evidence")
    page.wait_for_function(
        "() => { const i = document.querySelector('#archive-detail img');"
        " return i && i.complete && i.naturalWidth > 0; }"
    )
    page.wait_for_load_state("networkidle")
    shot(page, out, "archive-day", look)


def capture_look(browser: Browser, out: Path, look: str) -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        live_server(Path(tmp), write_setup_sites(Path(tmp))) as srv,
    ):
        port = urlsplit(srv.url).port
        if port in RESERVED_PORTS:
            raise RuntimeError(f"capture server landed on reserved port {port}")
        new_id = Ids()
        ingest = Ingest(srv.url, srv.clock)
        archived = seed_archive(srv, ingest, browser, new_id)
        night = seed_night(ingest, browser, new_id)
        # As the optional enricher would: the service-key description route.
        httpx.put(
            f"{srv.url}/api/v1/incidents/{night.yard}/description",
            json={
                "text": "One person walking along the fence line inside the equipment yard, "
                "heading toward the parked excavator.",
                "model": "qwen3-vl:2b-instruct",
            },
            headers={"X-Service-Key": ENRICHER_KEY},
        ).raise_for_status()
        frames = live_frames(browser)
        pace = Pacer(srv, ingest)
        ctx = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()
        page.goto(f"{srv.url}/login")
        page.evaluate("([k, v]) => localStorage.setItem(k, v)", [LOOK_KEY, look])
        page.reload()
        if look == "navy":  # Navy frame is the default: no attribute at all
            assert page.locator("html").get_attribute("data-look") is None
        else:
            expect(page.locator("html")).to_have_attribute("data-look", look)
        shot(page, out, "login", look)
        pace(40)
        login(page, srv.url)
        capture_alerts(page, ingest, new_id, pace, out, look)
        # Noise, Results and Audit before the live pages, so the audit trail is the same in
        # both looks (live pictures are audited per site as they are served).
        for name, path, gap in [("noise", "/noise", 60), ("results", "/results", 40),
                                ("audit", "/audit", 50)]:  # fmt: skip
            pace(gap)
            page.goto(f"{srv.url}{path}")
            page.wait_for_load_state("networkidle")
            if name == "results":  # nothing has been scored: the page says so
                expect(page.get_by_test_id("results-empty")).to_contain_text(
                    "No scoring report yet"
                )
            shot(page, out, name, look)
        pace(35)
        capture_live(page, srv, frames, out, look)
        pace(40)
        capture_next_phase(page, srv.url, out, look)
        pace(45)
        capture_archive(page, srv.url, archived, out, look)
        ctx.close()
        ingest.close()


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for look in LOOKS:
            capture_look(browser, out, look)
        browser.close()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "screens"))
