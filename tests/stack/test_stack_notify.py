"""Live phone-push test (Task 12b, R37). Needs the notify profile and the push settings in .env:

docker compose --profile demo --profile notify up -d
$env:SITEWATCH_STACK=1; uv run --env-file .env pytest -m stack -v

A synthetic ALERT goes through the console's ingest route (as a site agent would send it); the
test then polls ntfy as the PHONE user and finds the push. The incident is closed as a false
alarm afterwards so it does not sit in the demo queue.
"""

import json
import os
import secrets
import time
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from tests.stack.helpers import (
    CONSOLE_URL,
    NTFY_SERVICE,
    Stack,
    assert_ntfy_refuses_anonymous,
    compose_ps,
    service_running,
)

SITE = "construction-b"
PUSH_TIMEOUT_S = 40  # the console waits up to 15 s for a snapshot that never comes here


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        pytest.skip(f"{name} not set; run with `uv run --env-file .env pytest -m stack`")
    return value


@pytest.fixture
def ntfy_url() -> str:
    if not service_running(compose_ps(), NTFY_SERVICE):
        pytest.skip("ntfy is not running (docker compose --profile notify up -d)")
    _env("NTFY_URL")  # the console only pushes when this is set
    return _env("NTFY_BASE_URL").rstrip("/")


@pytest.mark.stack
def test_ntfy_refuses_anonymous_access(ntfy_url: str) -> None:
    assert_ntfy_refuses_anonymous(ntfy_url, _env("NTFY_TOPIC"))


@pytest.mark.stack
def test_alert_reaches_the_phone_user(stack: Stack, ntfy_url: str) -> None:
    topic = _env("NTFY_TOPIC")
    phone = (_env("NTFY_PHONE_USER"), _env("NTFY_PHONE_PASSWORD"))
    key = json.loads(_env("SITE_API_KEYS"))[SITE]
    iid = f"pushtest-{secrets.token_hex(4)}"
    now = datetime.now(UTC).isoformat()
    since = int(time.time()) - 5
    body: dict[str, Any] = {
        "incident_id": iid,
        "site_id": SITE,
        "camera": "con_yard",
        "seq": 1,
        "verdict": "ALERT",
        "priority": "high",
        "labels": ["person"],
        "top_score": 0.9,
        "rule_ids": ["CON-01"],
        "reasons": [f"stack push test {iid}"],
        "frigate_event_ids": [],
        "started_at": now,
        "updated_at": now,
        "ended_at": None,
        "condition_met_at": now,
        "demo_time": True,
    }
    resp = httpx.put(
        f"{CONSOLE_URL}/api/v1/ingest/incidents/{iid}",
        json=body,
        headers={"X-Site-Key": key},
        timeout=10,
    )
    assert resp.status_code == 200 and resp.json() == {"applied": True}, resp.status_code
    try:
        found: dict[str, Any] | None = None
        deadline = time.monotonic() + PUSH_TIMEOUT_S
        with httpx.Client(base_url=ntfy_url, auth=phone, timeout=10) as client:
            while found is None and time.monotonic() < deadline:
                r = client.get(f"/{topic}/json", params={"poll": "1", "since": str(since)})
                assert r.status_code == 200, f"phone poll: HTTP {r.status_code}"
                for line in r.text.splitlines():
                    msg = json.loads(line)
                    if msg.get("event") == "message" and iid in msg.get("message", ""):
                        found = msg
                if found is None:
                    time.sleep(2)
        assert found is not None, f"no push for {iid} within {PUSH_TIMEOUT_S}s"
        assert found["title"].startswith("Wardline · ALERT · ")
        assert found["title"].endswith(" · con_yard")
        assert found["priority"] == 4  # high
        assert found["tags"] == ["rotating_light"]
        assert "CON-01" in found["message"] and "DEMO TIME" in found["message"]
        audit = stack.client.get("/api/v1/audit").json()
        assert any(
            e["incident_id"] == iid and e["action"] == "push sent" and e["actor"] == "system:notify"
            for e in audit
        )
    finally:
        stack.client.post(
            f"/api/v1/incidents/{iid}/actions",
            json={
                "action": "false_alarm",
                "reason": "other",
                "note": "stack push test",
                "seen_verdict": "ALERT",
                "seen_incident_id": iid,
            },
        )


@pytest.mark.stack
def test_attachment_download_is_a_short_lived_capability_url(ntfy_url: str) -> None:
    """R40: ntfy serves /file/<id> without a login even under deny-all. Record what the live
    server does; if anonymous download works, the ID must be long and random and the file must
    expire within 1 h."""
    topic = _env("NTFY_TOPIC")
    publisher = (_env("NTFY_PUBLISHER_USER"), _env("NTFY_PUBLISHER_PASSWORD"))
    jpeg = b"\xff\xd8\xff\xe0" + b"stack-attachment-probe" * 4
    r = httpx.put(
        f"{ntfy_url}/{topic}",
        content=jpeg,
        headers={"Filename": "probe.jpg", "Message": "attachment probe"},
        auth=publisher,
        timeout=10,
    )
    assert r.status_code == 200, r.status_code
    msg = r.json()
    attachment = msg["attachment"]
    file_id = attachment["url"].rsplit("/", 1)[-1].split(".", 1)[0]
    anon = httpx.get(attachment["url"], timeout=10)
    print(f"anonymous GET /file/<id>: HTTP {anon.status_code}, id length {len(file_id)}")
    if anon.status_code == 200:
        assert anon.content == jpeg
        assert len(file_id) >= 12 and file_id.isalnum()
        assert attachment["expires"] - msg["time"] <= 3600
    else:
        assert anon.status_code in (401, 403)
