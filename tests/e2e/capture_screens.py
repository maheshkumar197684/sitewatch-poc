"""Capture 1920x1080 screenshots of the guard console with a realistic seeded night.

    uv run python -m tests.e2e.capture_screens <output-dir>

Starts a throwaway console (temp dir), seeds it through the real ingest API, renders synthetic
CCTV snapshots with Chromium, signs in and screenshots /, /noise, /results, /audit and
/next-phase. Nothing touches data/ or .env.
"""

import re
import sys
import tempfile
from pathlib import Path

import httpx
from playwright.sync_api import Browser, Page, expect, sync_playwright

from tests.e2e.support import (
    ENRICHER_KEY,
    OPERATOR_PASSWORD,
    OPERATOR_USER,
    Ingest,
    live_server,
)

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
// bounding box (as Frigate draws it with bbox=1)
g.strokeStyle = p.boxColor; g.lineWidth = 4; g.strokeRect(p.box[0], p.box[1], p.box[2], p.box[3]);
g.fillStyle = p.boxColor; g.fillRect(p.box[0] - 2, p.box[1] - 30, 150, 30);
g.fillStyle = '#000'; g.font = 'bold 20px Consolas, monospace';
g.fillText(p.label, p.box[0] + 6, p.box[1] - 8);
// OSD
g.fillStyle = 'rgba(255,255,255,0.85)'; g.font = '24px Consolas, monospace';
g.fillText(p.osd, 24, 40);
</script></body></html>"""


def snapshot(browser: Browser, **params: object) -> bytes:
    import json

    defaults: dict[str, object] = {
        "seed": 7,
        "lampX": 900,
        "blocks": [[80, 220, 300, 220], [760, 250, 380, 190]],
        "boxColor": "#ff3b30",
    }
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    page.set_content(FRAME_HTML % {"params": json.dumps({**defaults, **params})})
    data = page.locator("#c").screenshot(type="jpeg", quality=82)
    page.close()
    return data


def seed_demo(ingest: Ingest, browser: Browser) -> list[str]:
    ingest.step_s = 19
    motion = [
        ("construction-b", "yard", 140),
        ("construction-b", "gate", 96),
        ("warehouse-a", "dock", 88),
        ("warehouse-a", "yard", 41),
        ("retail-c", "entrance", 47),
    ]
    for site, cam, n in motion:
        ingest.motion(site, cam, n, every_s=37)
    ids: list[str] = []
    yard = ingest.incident(
        site="construction-b",
        camera="yard",
        verdict="ALERT",
        ago_s=95,
        duration_s=12,
        rule_ids=["CON-01"],
        reasons=["person in equipment yard after hours", "zone=yard, present 12 s"],
        top_score=0.91,
        demo_time=True,
    )
    ids.append(yard)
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
    door = ingest.incident(
        site="warehouse-a",
        camera="door",
        verdict="ALERT",
        ago_s=760,
        duration_s=21,
        rule_ids=["WH-01"],
        reasons=["person at door after hours"],
        top_score=0.88,
        demo_time=True,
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
    ids.append(door)
    ids.append(
        ingest.incident(
            site="retail-c",
            camera="entrance",
            verdict="REVIEW",
            ago_s=330,
            duration_s=3,
            rule_ids=[],
            reasons=["possible person, low confidence"],
            top_score=0.62,
            demo_time=True,
        )
    )
    ids.append(
        ingest.incident(
            site="warehouse-a",
            camera="dock",
            verdict="REVIEW",
            ago_s=1300,
            duration_s=7,
            rule_ids=[],
            reasons=["person, no matching rule"],
            top_score=0.71,
            demo_time=True,
        )
    )
    for i, (site, cam, label, reason, kind, box) in enumerate(
        [
            ("construction-b", "gate", "bird", "Bird", "bird", [700, 200, 90, 60]),
            ("retail-c", "entrance", "car", "Car parked, not in a monitored zone", "car",
             [420, 380, 420, 190]),
            ("construction-b", "yard", "cat", "Animal (cat) — not a person", "bird",
             [880, 520, 90, 60]),
            ("warehouse-a", "dock", "person", "Allowed: staffed shift 22:00–06:00 (dock crew)",
             "person", [640, 250, 110, 240]),
        ]
    ):  # fmt: skip
        iid = ingest.incident(
            site=site,
            camera=cam,
            verdict="DISMISSED",
            ago_s=1800 + i * 900,
            labels=[label],
            reasons=[reason],
            rule_ids=[],
            top_score=0.7 + i * 0.05,
            demo_time=True,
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
                osd=f"{site.upper()}  {cam}",
                boxColor="#8e8e93",
            ),
            site=site,
        )
    ingest.step_s = 0
    # Heartbeats last, so every keyed site is "online" at the (advanced) fake time.
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "online", "yard": "online"})
    ingest.heartbeat("construction-b", {"yard": "online", "gate": "online"})
    ingest.heartbeat(
        "retail-c",
        {"entrance": "online", "rear": "offline"},
        config_version="v3",
        config_error="rules/retail.yaml: zone 'parking' is not defined for camera 'rear'",
    )
    return ids


def login(page: Page, url: str) -> None:
    page.goto(f"{url}/login")
    page.get_by_label("User").fill(OPERATOR_USER)
    page.get_by_label("Password").fill(OPERATOR_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_test_id("live-indicator")).to_have_text("LIVE")


def capture_next_phase(page: Page, url: str, out: Path) -> None:
    """One screenshot per mockup tab (as Admin); the zones tab shows a half-drawn zone."""
    page.goto(f"{url}/next-phase")
    page.wait_for_load_state("networkidle")
    tabs = ["Login", "Users", "Sites", "Zones", "Rules", "Alert routing"]
    for name in tabs:
        page.locator("#mock-tabs").get_by_role("tab", name=re.compile(f"^{name}")).click()
        if name == "Zones":
            panel = page.locator("#panel-zones")
            panel.get_by_label("Site", exact=True).select_option(label="Construction B")
            box = panel.locator(".zone-overlay").bounding_box()
            if box:
                for fx, fy in [(0.25, 0.3), (0.65, 0.3), (0.7, 0.75), (0.2, 0.7)]:
                    page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
        if name == "Rules":
            page.locator("#panel-rules").get_by_label("Site", exact=True).select_option(
                label="Care D"
            )
        page.screenshot(path=str(out / f"next-phase-{name.lower().replace(' ', '-')}.png"))


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as tmp,
        live_server(Path(tmp)) as srv,
        sync_playwright() as p,
    ):
        browser = p.chromium.launch()
        ingest = Ingest(srv.url, srv.clock)
        ids = seed_demo(ingest, browser)
        # As the optional enricher would (Task 14): the service-key description route.
        r = httpx.put(
            f"{srv.url}/api/v1/incidents/{ids[0]}/description",
            json={
                "text": "One person walking along the fence line inside the equipment yard, "
                "heading towards the parked excavator.",
                "model": "qwen3-vl:2b-instruct",
            },
            headers={"X-Service-Key": ENRICHER_KEY},
        )
        r.raise_for_status()
        ctx = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()
        page.goto(f"{srv.url}/login")
        page.screenshot(path=str(out / "login.png"))
        login(page, srv.url)
        page.get_by_test_id("queue-row").first.click()
        page.wait_for_timeout(400)
        page.screenshot(path=str(out / "console.png"))
        page.get_by_role("button", name="False alarm").click()
        page.get_by_label("Reason").select_option("insect/spider")
        page.screenshot(path=str(out / "console-false-alarm.png"))
        page.get_by_role("button", name="Cancel").click()
        # A new ALERT arriving live (captured mid-flash).
        ingest.incident(
            site="warehouse-a",
            camera="yard",
            verdict="ALERT",
            ago_s=4,
            rule_ids=["WH-01"],
            reasons=["person in yard after hours"],
            top_score=0.84,
            demo_time=True,
        )
        expect(page.get_by_test_id("queue-row")).to_have_count(5)
        page.wait_for_timeout(250)
        page.screenshot(path=str(out / "console-new-alert.png"))
        page.get_by_test_id("queue-row").nth(1).click()
        page.get_by_role("button", name="Escalate").click()
        page.get_by_label("Note").fill("Called site supervisor; police requested.")
        page.get_by_role("button", name="Confirm").click()
        expect(page.get_by_test_id("action-feedback")).to_contain_text("Escalated")
        expect(page.get_by_test_id("escalated-row")).to_have_count(1)
        page.wait_for_timeout(300)
        page.screenshot(path=str(out / "console-escalated.png"))
        for name, path in [
            ("noise", "/noise"),
            ("results", "/results"),
            ("audit", "/audit"),
            ("next-phase", "/next-phase"),
        ]:
            page.goto(f"{srv.url}{path}")
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(out / f"{name}.png"))
        capture_next_phase(page, srv.url, out)
        page.goto(f"{srv.url}/noise")
        page.screenshot(path=str(out / "noise-full.png"), full_page=True)
        ingest.close()
        browser.close()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "screens"))
