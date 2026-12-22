"""Live-stack smoke tests. Run with the demo stack up:

docker compose --profile demo up -d --build
$env:SITEWATCH_STACK=1; uv run pytest -m stack -v
"""

import subprocess
import time
from typing import Any

import pytest

from tests.stack.helpers import REPO, Stack, published_ports

ONLINE_TIMEOUT_S = 120
DEMO_SITES = {"warehouse-a", "construction-b", "retail-c", "care-d"}


@pytest.mark.stack
def test_person_clip_reaches_console_as_alert(stack: Stack) -> None:
    if not (stack.clips_dir / "con_yard_intruder.mp4").is_file():
        pytest.skip("needs footage: con_yard_intruder.mp4 is not in the clips dir yet")
    stack.play("con_yard_intruder.mp4")
    inc = stack.wait_for_incident(camera="con_yard", verdict="ALERT", timeout=60)
    assert inc["rule_ids"] == ["CON-01"]


@pytest.mark.stack
def test_ports_only_on_localhost() -> None:
    out = subprocess.run(
        ["docker", "compose", "ps", "--format", "json"],
        capture_output=True,
        text=True,
        cwd=REPO,
        check=True,
    ).stdout
    ports = published_ports(out)
    assert "127.0.0.1:8080" in ports, ports  # the stack is actually up
    assert all(p.startswith("127.0.0.1:") for p in ports), ports


@pytest.mark.stack
def test_all_sites_online_with_cameras(stack: Stack) -> None:
    """Synth clips -> MediaMTX -> Frigate -> MQTT stats -> agent heartbeats -> outbox -> console."""
    deadline = time.monotonic() + ONLINE_TIMEOUT_S
    sites: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        sites = stack.sites()
        ready = {
            s["site_id"]
            for s in sites
            if s["online"]
            and s["cameras"]
            and all(state == "online" for state in s["cameras"].values())
        }
        if DEMO_SITES <= ready:
            return
        time.sleep(3)
    summary = {s["site_id"]: (s["online"], s["cameras"]) for s in sites}
    pytest.fail(f"not all sites online with cameras within {ONLINE_TIMEOUT_S}s: {summary}")
