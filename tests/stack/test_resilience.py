"""Resilience tests against the live demo stack (Task 15, R45). Run with the stack up:

docker compose --profile demo up -d --build
$env:SITEWATCH_STACK=1; uv run pytest -m stack tests/stack/test_resilience.py -v

SOAK_OUTAGE_S (default 120; the plan's 600 via env) sets how long the console is down.

The camera recovery timeout is 180 s (brief: 120 s) because Frigate's ffmpeg reconnects with
a growing backoff after the stream returns (plus the stats interval), so "online again" can
take longer than "offline" did; the extra margin avoids a flaky failure.

The outage test raises a real ALERT: with the `notify` profile up it sends a real phone push.
The incident is closed as a false alarm ("stack resilience test") afterwards.
"""

import os
import secrets
import time

import pytest

from tests.stack.helpers import (
    Stack,
    frigate_event,
    leaked_secret_names,
    mosquitto_publish,
    operator_password,
    outbox_counts,
    secret_values,
)

CAMERA = "con_yard"
ZONE = "equipment_yard"  # CON-01: person in perimeter/equipment_yard >= 5 s, 18:00-06:00
OUTAGE_S = float(os.environ.get("SOAK_OUTAGE_S", "120"))
DRAIN_TIMEOUT_S = 180


def _inject_person(event_id: str) -> None:
    """A person standing in the equipment yard for ~10 s, as Frigate would report it. No clip
    with a person exists yet (manifest `clips: []`), so the event goes straight onto MQTT."""
    start = time.time()
    mosquitto_publish("frigate/events", frigate_event("new", event_id, CAMERA, [ZONE], start))
    for _ in range(5):
        time.sleep(2)
        mosquitto_publish(
            "frigate/events", frigate_event("update", event_id, CAMERA, [ZONE], start)
        )
    mosquitto_publish(
        "frigate/events",
        frigate_event("end", event_id, CAMERA, [ZONE], start, end_time=time.time()),
    )


def _wait_drained(timeout: float) -> int | None:
    """Wait until the outbox is empty; returns the last pending_count read."""
    deadline = time.monotonic() + timeout
    pending: int | None = None
    while time.monotonic() < deadline:
        pending, _dead = outbox_counts()
        if pending == 0:
            return 0
        time.sleep(3)
    return pending


@pytest.mark.stack
def test_central_outage_loses_nothing(stack: Stack) -> None:
    demo_time = stack.env.get("DEMO_SITE_TIME", "")
    if not demo_time:
        pytest.skip("needs DEMO_SITE_TIME (e.g. 23:00) so CON-01's 18:00-06:00 window is active")
    _pending, dead_before = outbox_counts()
    assert dead_before is not None, "could not read the site agent's outbox"
    event_id = f"stacktest-{int(time.time())}-{secrets.token_hex(3)}"
    stack.stop("console")
    try:
        _inject_person(event_id)
        time.sleep(max(0.0, OUTAGE_S - 12))
        queued, _ = outbox_counts()
        assert queued is not None and queued > 0, "nothing queued while the console was down"
    finally:
        stack.start("console")
    stack.wait_healthy("console", timeout=120)
    inc = stack.wait_for_incident(camera=CAMERA, verdict="ALERT", timeout=120, event_id=event_id)
    try:
        assert inc["rule_ids"] == ["CON-01"]
        assert inc["site_id"] == "construction-b"
        assert _wait_drained(DRAIN_TIMEOUT_S) == 0, "outbox did not drain"
        _pending, dead_after = outbox_counts()
        assert dead_after == dead_before, "items were dead-lettered during the outage"
    finally:
        stack.client.post(
            f"/api/v1/incidents/{inc['incident_id']}/actions",
            json={
                "action": "false_alarm",
                "reason": "other",
                "note": "stack resilience test",
                "seen_verdict": inc["verdict"],
                "seen_incident_id": inc["incident_id"],
            },
        )


@pytest.mark.stack
def test_camera_disconnect_shows_offline_then_recovers(stack: Stack) -> None:
    assert stack.wait_site_camera("retail-c", "ret_entrance", "online", timeout=120)
    stack.pause_stream("ret_entrance")
    try:
        assert stack.wait_site_camera("retail-c", "ret_entrance", "offline", timeout=120)
    finally:
        stack.resume_stream("ret_entrance")
    assert stack.wait_site_camera("retail-c", "ret_entrance", "online", timeout=180)


@pytest.mark.stack
def test_no_credentials_in_logs(stack: Stack) -> None:
    env = dict(stack.env)
    env.setdefault("SITEWATCH_OPERATOR_PASSWORD", operator_password())
    secrets_by_name = secret_values(env)
    # Assert on names only: a failing `in` would print the whole name -> value dict.
    names = set(secrets_by_name)
    assert {"MQTT_PASSWORD", "SITEWATCH_SESSION_SECRET"} <= names
    logs = stack.all_logs()
    # The length is computed first so a failure never shows (part of) the logs themselves.
    log_chars = len(logs)
    assert log_chars > 1000, "no container logs collected"
    leaked = leaked_secret_names(logs, secrets_by_name)
    assert leaked == [], f"secret values found in container logs: {leaked}"
