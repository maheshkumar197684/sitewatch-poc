"""Live-stack smoke tests. Run with the demo stack up:

docker compose --profile demo up -d --build
$env:SITEWATCH_STACK=1; uv run pytest -m stack -v
"""

import os
import time
from typing import Any

import pytest

from tests.stack.helpers import (
    NTFY_SERVICE,
    Stack,
    assert_ntfy_refuses_anonymous,
    compose_ps,
    compose_ps_records,
    port_violations,
    published_ports,
    service_running,
)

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
    """Localhost only, with one documented exception (R37): ntfy's 2586 on NTFY_BIND, allowed
    only while the notify profile is up and only with ntfy's login enforced."""
    out = compose_ps()
    ports = published_ports(out)
    assert "127.0.0.1:8080" in ports, ports  # the stack is actually up
    allow_lan = os.environ.get("NTFY_ALLOW_CLEARTEXT_LAN", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    assert port_violations(out, allow_cleartext_lan=allow_lan) == [], ports
    ntfy_ports = [
        f"{pub.get('URL')}:{pub['PublishedPort']}"
        for r in compose_ps_records(out)
        if r.get("Service") == NTFY_SERVICE
        for pub in r.get("Publishers") or []
        if pub.get("PublishedPort")
    ]
    if ntfy_ports:
        assert service_running(out, NTFY_SERVICE), "ntfy port published without the service up"
        for addr in ntfy_ports:
            assert_ntfy_refuses_anonymous(f"http://{addr}")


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
