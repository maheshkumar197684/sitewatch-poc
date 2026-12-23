"""Capture 1920x1080 screenshots of every Wardline console page, in both looks.

    uv run python -m tests.e2e.capture_screens <output-dir>

Starts a throwaway console (temp dir, a free local port), seeds a clean, realistic night through
the real ingest API, renders synthetic CCTV pictures with Chromium, signs in and writes
`<page>-navy.png` and `<page>-control-room.png` for: login, alerts (plus new alert, false alarm
and escalated), live cameras, live video, noise, results, audit and each next-phase tab.
Nothing touches data/, .env, Docker or the demo stack's ports.

The data is this script's own: no e2e test fixtures (they carry XSS probe strings), and every
page's visible text is checked for markup or test residue before its screenshot is kept.
Chromium here cannot play H.264, so Live video is captured in its designed "Connecting…" state.
"""

import json
import random
import re
import sys
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

from sitewatch.contracts import Verdict
from sitewatch.results_model import IncidentView, NoiseCounts
from sitewatch.sim.footage import LabelEvent, Labels, RunEntry
from sitewatch.sim.score import score
from tests.e2e.support import (
    ENRICHER_KEY,
    OPERATOR_PASSWORD,
    OPERATOR_USER,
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


def seed_night(ingest: Ingest, browser: Browser, new_id: Ids) -> list[str]:
    """Four sites after hours: two ALERTs, two REVIEWs, four dismissed, a config error."""

    def incident(**kw: Any) -> str:
        return ingest.incident(new_id(), **kw)

    ingest.step_s = 19
    for site, cam, n in [
        ("construction-b", "yard", 140),
        ("construction-b", "gate", 96),
        ("warehouse-a", "dock", 88),
        ("warehouse-a", "yard", 41),
        ("retail-c", "entrance", 47),
    ]:
        ingest.motion(site, cam, n, every_s=37)
    yard = incident(
        site="construction-b",
        camera="yard",
        verdict="ALERT",
        ago_s=95,
        duration_s=12,
        rule_ids=["CON-01"],
        reasons=["person in equipment yard after hours", "in zone equipment_yard for 12 s"],
        top_score=0.91,
    )
    ingest.media(
        yard,
        "snapshot",
        snapshot(
            browser,
            kind="person",
            box=[560, 250, 110, 240],
            label="person 91%",
            osd="CONSTRUCTION B  yard",
        ),
    )
    door = incident(
        site="warehouse-a",
        camera="door",
        verdict="ALERT",
        ago_s=760,
        duration_s=21,
        rule_ids=["WH-01"],
        reasons=["person at door after hours"],
        top_score=0.88,
    )
    ingest.media(
        door,
        "snapshot",
        snapshot(
            browser,
            seed=11,
            kind="person",
            box=[300, 240, 110, 240],
            label="person 88%",
            osd="WAREHOUSE A  door",
            lampX=380,
        ),
        site="warehouse-a",
    )
    incident(
        site="retail-c",
        camera="entrance",
        verdict="REVIEW",
        ago_s=330,
        duration_s=3,
        rule_ids=[],
        reasons=["possible person, low confidence"],
        top_score=0.62,
    )
    incident(
        site="warehouse-a",
        camera="dock",
        verdict="REVIEW",
        ago_s=1300,
        duration_s=7,
        rule_ids=[],
        reasons=["person, no matching rule"],
        top_score=0.71,
    )
    for i, (site, cam, label, reason, kind, box) in enumerate(
        [
            ("construction-b", "gate", "bird", "Bird", "bird", [700, 200, 90, 60]),
            ("retail-c", "entrance", "car", "Car parked, not in a monitored zone", "car",
             [420, 380, 420, 190]),
            ("construction-b", "yard", "cat", "Animal (cat), not a person", "bird",
             [880, 520, 90, 60]),
            ("warehouse-a", "dock", "person",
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
        ingest.media(
            iid,
            "snapshot",
            snapshot(
                browser,
                seed=20 + i,
                kind=kind,
                box=box,
                label=f"{label} {70 + i * 5}%",
                osd=f"{OSD[site]}  {cam}",
                boxColor="#8e8e93",
            ),
            site=site,
        )
    ingest.step_s = 0
    # Last night's frame from Construction B's configured camera, for the Zones mockup tab. It
    # is older than the 12-hour window, so it shows on no other page but the audit trail.
    older = incident(
        site="construction-b",
        camera="con_yard",
        verdict="DISMISSED",
        ago_s=26 * 3600,
        labels=["person"],
        reasons=["outside monitoring schedule"],
        rule_ids=[],
        top_score=0.74,
    )
    ingest.media(
        older,
        "snapshot",
        snapshot(browser, seed=41, osd="CONSTRUCTION B  con_yard", lampX=640),
    )
    # Heartbeats last, so every keyed site is "online" at the (advanced) fake time.
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "online", "yard": "online"})
    ingest.heartbeat("construction-b", {"yard": "online", "gate": "online"})
    ingest.heartbeat(
        "retail-c",
        {"entrance": "online", "rear": "offline"},
        config_version="v3",
        config_error="rules/retail.yaml: zone 'parking' is not defined for camera 'rear'",
    )
    return [yard, door]


LIVE_CAMERAS = [
    ("construction-b", "yard", 7, 900),
    ("construction-b", "gate", 12, 420),
    ("warehouse-a", "dock", 17, 640),
    ("warehouse-a", "door", 11, 380),
    ("warehouse-a", "yard", 23, 1000),
    ("retail-c", "entrance", 29, 520),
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


# One scored run of staged test footage: 20 real events (all caught, one late duplicate) and
# 8 noise events, one of which (a cat on the yard camera) drew a false ALERT.
SCORED_CLIPS = [
    ("con_yard_fence_climb.mp4", "con_yard", "person climbs the perimeter fence", 3),
    ("con_yard_walk_through.mp4", "con_yard", "person walks the equipment yard", 3),
    ("wh_dock_after_hours.mp4", "wh_dock", "person at the dock door after hours", 3),
    ("wh_dock_vehicle.mp4", "wh_dock", "person steps out of a parked van", 2),
    ("ret_entrance_loiter.mp4", "ret_entrance", "person waits at the entrance", 3),
    ("ret_entrance_night.mp4", "ret_entrance", "person tries the entrance door", 2),
    ("care_exit_wander.mp4", "care_exit", "resident leaves through the exit door", 2),
    ("care_exit_visitor.mp4", "care_exit", "person at the exit door after hours", 2),
]
SCORED_NOISE = ["cat", "headlights", "rain", "moth", "fox", "swaying tree", "shadow", "bird"]


def seed_results(srv: LiveServer, new_id: Ids) -> None:
    """A scoring report from the real scorer, on a staged run built here (test footage)."""
    t0 = srv.clock.now() - timedelta(hours=3)
    run: list[RunEntry] = []
    labels: dict[str, Labels] = {}
    incidents: list[IncidentView] = []
    latencies = iter(
        [1.6, 2.1, 1.9, 2.4, 1.7, 3.1, 2.2, 1.8, 2.6, 2.0, 1.5, 2.8, 2.3, 1.9, 3.4, 2.1, 1.7,
         2.5, 2.2, 1.8]
    )  # fmt: skip
    noise = iter(SCORED_NOISE)
    for c, (clip, cam, what, n) in enumerate(SCORED_CLIPS):
        start = t0 + timedelta(minutes=12 * c)
        run.append(RunEntry(clip=clip, camera=cam, wall_start=start))
        events: list[LabelEvent] = []
        for k in range(n):
            at = 20.0 + 60 * k
            ev = LabelEvent(f"{clip[:-4].replace('_', '-')}-{k + 1}", "real", what, at,
                            at + 25, "ALERT", at + 4)  # fmt: skip
            events.append(ev)
            lat = next(latencies)
            incidents.append(
                IncidentView(
                    incident_id=new_id(),
                    camera=cam,
                    verdict=Verdict.ALERT,
                    started_at=start + timedelta(seconds=at + 1),
                    ended_at=start + timedelta(seconds=at + 24),
                    first_alert_received_at=start + timedelta(seconds=at + 4 + lat),
                )
            )
        events.append(LabelEvent(f"{clip[:-4].replace('_', '-')}-n", "noise", next(noise),
                                 230, 240, "DISMISSED", None))  # fmt: skip
        labels[clip] = Labels(events=events)
    # The one false ALERT: the cat on the yard camera; the one duplicate: a re-alert on a climb.
    yard = run[0].wall_start
    incidents.append(
        IncidentView(
            incident_id=new_id(),
            camera="con_yard",
            verdict=Verdict.ALERT,
            started_at=yard + timedelta(seconds=231),
            ended_at=yard + timedelta(seconds=236),
            first_alert_received_at=yard + timedelta(seconds=234),
        )
    )
    incidents.append(
        IncidentView(
            incident_id=new_id(),
            camera="con_yard",
            verdict=Verdict.ALERT,
            started_at=yard + timedelta(seconds=36),
            ended_at=yard + timedelta(seconds=44),
            first_alert_received_at=yard + timedelta(seconds=37),
        )
    )
    for i in range(4):
        incidents.append(
            IncidentView(
                incident_id=new_id(),
                camera="ret_entrance",
                verdict=Verdict.REVIEW,
                started_at=run[4].wall_start + timedelta(seconds=300 + 20 * i),
                ended_at=run[4].wall_start + timedelta(seconds=306 + 20 * i),
            )
        )
    report = score(run, labels, incidents, NoiseCounts(motion_triggers=486), now=srv.clock.now())
    d = srv.app.state.settings.data_dir / "results"
    d.mkdir(parents=True, exist_ok=True)
    stamp = srv.clock.now().strftime("%Y%m%dT%H%M%SZ")
    (d / f"score-{stamp}.json").write_text(report.model_dump_json(), encoding="utf-8")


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
    page.screenshot(path=str(out / f"{name}-{look}.png"))


def login(page: Page, url: str) -> None:
    page.goto(f"{url}/login")
    page.get_by_label("Username").fill(OPERATOR_USER)
    page.get_by_label("Password").fill(OPERATOR_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_test_id("live-indicator")).to_have_text("LIVE")


def capture_alerts(page: Page, ingest: Ingest, new_id: Ids, out: Path, look: str) -> None:
    rows = page.get_by_test_id("queue-row")
    rows.first.click()
    expect(page.get_by_role("button", name="Acknowledge")).to_be_visible()
    page.wait_for_timeout(400)
    shot(page, out, "alerts", look)
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("lights/shadows")
    page.get_by_label("Details (optional)").fill("Shadow from the yard light; nobody on camera.")
    shot(page, out, "alerts-false-alarm", look)
    page.get_by_role("button", name="Cancel").click()
    # A new ALERT arriving live, captured mid-flash.
    ingest.incident(
        new_id(),
        site="warehouse-a",
        camera="yard",
        verdict="ALERT",
        ago_s=4,
        rule_ids=["WH-01"],
        reasons=["person in yard after hours"],
        top_score=0.84,
    )
    expect(rows).to_have_count(5)
    page.wait_for_timeout(250)
    shot(page, out, "alerts-new-alert", look)
    rows.nth(1).click()
    page.get_by_role("button", name="Escalate").click()
    page.get_by_label("Note").fill("Called site supervisor; police requested.")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("Escalated")
    expect(page.get_by_test_id("escalated-row")).to_have_count(1)
    page.wait_for_timeout(300)
    shot(page, out, "alerts-escalated", look)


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
            panel.get_by_label("Site", exact=True).select_option(label="Construction B")
            expect(panel.locator(".zone-stage img")).to_be_visible()
            page.wait_for_function(
                "() => { const i = document.querySelector('#panel-zones .zone-stage img');"
                " return i && i.complete && i.naturalWidth > 0; }"
            )
            box = panel.locator(".zone-overlay").bounding_box()
            assert box is not None
            for fx, fy in [(0.18, 0.62), (0.52, 0.6), (0.6, 0.92), (0.12, 0.95)]:
                page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
            panel.get_by_label("Zone name").fill("laydown_area")
        if name == "Rules":
            panel.get_by_label("Site", exact=True).select_option(label="Construction B")
        shot(page, out, f"next-phase-{name.lower().replace(' ', '-')}", look)
    tabs.get_by_role("tab", name=re.compile("^Sites")).click()
    card = page.get_by_test_id("mock-site").filter(has_text="Warehouse A")
    card.get_by_role("button", name="Find cameras").click()
    expect(card.get_by_role("table", name="Devices found")).to_be_visible()
    card.get_by_label("Select 192.168.10.12").check()
    card.get_by_label("Select 192.168.10.13").check()
    card.get_by_label("Select 192.168.10.14").check()
    card.get_by_label("Name for 192.168.10.12").fill("dock_door_2")
    card.get_by_label("Name for 192.168.10.13").fill("aisle_dome_1")
    card.get_by_label("Camera login user").fill("viewer")
    card.get_by_label("Camera login password").fill("not-a-real-password")
    card.get_by_role("button", name="Test login").click()
    expect(card.locator(".find-status.is-failed")).to_have_text("Login failed")
    # The card's head (site name, Find cameras) just under the status strip.
    card.evaluate(
        "c => window.scrollBy(0, c.getBoundingClientRect().top"
        " - document.getElementById('status-strip').getBoundingClientRect().bottom - 16)"
    )
    shot(page, out, "next-phase-find-cameras", look)


def capture_look(browser: Browser, out: Path, look: str) -> None:
    with tempfile.TemporaryDirectory() as tmp, live_server(Path(tmp)) as srv:
        port = urlsplit(srv.url).port
        if port in RESERVED_PORTS:
            raise RuntimeError(f"capture server landed on reserved port {port}")
        new_id = Ids()
        ingest = Ingest(srv.url, srv.clock)
        yard, _door = seed_night(ingest, browser, new_id)
        seed_results(srv, new_id)
        # As the optional enricher would: the service-key description route.
        httpx.put(
            f"{srv.url}/api/v1/incidents/{yard}/description",
            json={
                "text": "One person walking along the fence line inside the equipment yard, "
                "heading toward the parked excavator.",
                "model": "qwen3-vl:2b-instruct",
            },
            headers={"X-Service-Key": ENRICHER_KEY},
        ).raise_for_status()
        frames = live_frames(browser)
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
        login(page, srv.url)
        capture_alerts(page, ingest, new_id, out, look)
        capture_live(page, srv, frames, out, look)
        for name, path in [("noise", "/noise"), ("results", "/results"), ("audit", "/audit")]:
            page.goto(f"{srv.url}{path}")
            page.wait_for_load_state("networkidle")
            shot(page, out, name, look)
        capture_next_phase(page, srv.url, out, look)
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
