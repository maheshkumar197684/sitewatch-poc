"""Task A3: the Alerts page's "Recently handled" list, per-site windows and the archived 409."""

import html
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.db import Repository
from sitewatch.console.settings import ConsoleSettings
from tests.conftest import FakeClock
from tests.console.test_operator_api import Ingest, act, login


@pytest.fixture
def settings(settings: ConsoleSettings) -> ConsoleSettings:
    # warehouse-a is on the Alert package (12 h); the other sites keep the 24 h default.
    text = settings.sites_file.read_text(encoding="utf-8")
    text = text.replace(
        "  - site_id: warehouse-a\n", "  - site_id: warehouse-a\n    package: alert\n"
    )
    settings.sites_file.write_text(text, encoding="utf-8")
    return settings


@pytest.fixture
def authed(app: FastAPI) -> TestClient:
    c = TestClient(app)
    assert login(c).status_code == 303
    return c


@pytest.fixture
def ingest(client: TestClient, hdr: Any) -> Ingest:
    return Ingest(client, hdr)


def handled(c: TestClient, query: str = "") -> list[dict[str, Any]]:
    r = c.get(f"/api/v1/handled{query}")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def archive(repo: Repository, iid: str, clock: FakeClock) -> None:
    assert repo.mark_archived(iid, {}, clock.now())


def test_handled_lists_acknowledged_and_false_alarm_newest_first(
    authed: TestClient, ingest: Ingest, clock: FakeClock
) -> None:
    ingest.incident("a-1", verdict="ALERT", camera="dock")
    ingest.incident("r-1", site="retail-c", verdict="REVIEW", camera="door")
    ingest.incident("open-1", verdict="ALERT", camera="gate")
    ingest.incident("esc-1", verdict="ALERT", camera="yard")
    assert act(authed, "acknowledge", "a-1").status_code == 200
    clock.advance(60)
    assert (
        act(authed, "false_alarm", "r-1", reason="lights/shadows", note="glare").status_code == 200
    )
    assert act(authed, "escalate", "esc-1", note="police called").status_code == 200

    items = handled(authed)
    assert [i["incident_id"] for i in items] == ["r-1", "a-1"]
    first, second = items
    assert set(first) == {
        "incident_id", "site_id", "site_name", "camera", "verdict", "status", "reason",
        "handled_at", "handled_by", "description",
    }  # fmt: skip
    assert first["status"] == "false_alarm" and first["reason"] == "lights/shadows"
    assert first["handled_by"] == "op" and first["site_name"] == "retail-c"
    assert first["verdict"] == "REVIEW" and first["camera"] == "door"
    assert datetime.fromisoformat(first["handled_at"]) == clock.now()
    assert second["status"] == "acknowledged" and second["reason"] is None
    assert datetime.fromisoformat(second["handled_at"]) == clock.now() - timedelta(seconds=60)
    assert second["description"] is None
    assert [i["incident_id"] for i in handled(authed, "?limit=1")] == ["r-1"]
    assert authed.get("/api/v1/handled?limit=0").status_code == 422


def test_handled_uses_latest_guard_action(authed: TestClient, ingest: Ingest) -> None:
    ingest.incident("a-1", verdict="ALERT")
    assert act(authed, "escalate", "a-1", note="called").status_code == 200
    assert act(authed, "false_alarm", "a-1", reason="animal").status_code == 200
    (item,) = handled(authed)
    assert item["status"] == "false_alarm" and item["reason"] == "animal"


def test_handled_excludes_auto_closed_and_archived(
    authed: TestClient, ingest: Ingest, repo: Repository, clock: FakeClock
) -> None:
    ingest.incident("dis-1", verdict="DISMISSED", reasons=["cat"])
    ingest.incident("a-1", verdict="ALERT", camera="dock")
    ingest.incident("a-2", verdict="ALERT", camera="gate")
    assert act(authed, "acknowledge", "a-1").status_code == 200
    assert act(authed, "acknowledge", "a-2").status_code == 200
    archive(repo, "a-2", clock)
    assert repo.get_incident("dis-1").status == "auto_closed"  # type: ignore[union-attr]
    assert [i["incident_id"] for i in handled(authed)] == ["a-1"]


def test_handled_requires_session(client: TestClient) -> None:
    assert client.get("/api/v1/handled").status_code == 401


def test_incidents_list_excludes_archived(
    authed: TestClient, ingest: Ingest, repo: Repository, clock: FakeClock
) -> None:
    ingest.incident("a-1", verdict="ALERT", camera="dock")
    ingest.incident("a-2", verdict="ALERT", camera="gate")
    assert act(authed, "acknowledge", "a-1").status_code == 200
    assert act(authed, "acknowledge", "a-2").status_code == 200
    archive(repo, "a-2", clock)
    ids = [i["incident_id"] for i in authed.get("/api/v1/incidents").json()]
    assert ids == ["a-1"]
    ack = authed.get("/api/v1/incidents?status=acknowledged").json()
    assert [i["incident_id"] for i in ack] == ["a-1"]


def test_incident_detail_reports_archived_and_local_day(
    authed: TestClient, ingest: Ingest, repo: Repository, clock: FakeClock
) -> None:
    ingest.incident("a-1", verdict="ALERT")
    j = authed.get("/api/v1/incidents/a-1").json()
    assert j["archived"] is False and j["local_day"] == "2026-12-21"
    assert act(authed, "acknowledge", "a-1").status_code == 200
    archive(repo, "a-1", clock)
    j = authed.get("/api/v1/incidents/a-1").json()
    assert j["archived"] is True and j["local_day"] == "2026-12-21"


@pytest.mark.parametrize("action", ["acknowledge", "escalate", "false_alarm"])
def test_action_on_archived_incident_is_409(
    authed: TestClient, ingest: Ingest, repo: Repository, clock: FakeClock, action: str
) -> None:
    ingest.incident("a-1", verdict="ALERT")
    assert act(authed, "acknowledge", "a-1").status_code == 200
    archive(repo, "a-1", clock)
    before = repo.get_incident("a-1")
    r = act(authed, action, "a-1", reason="animal", note="late")
    assert r.status_code == 409
    assert r.json() == {"detail": "incident is archived"}
    after = repo.get_incident("a-1")
    assert after == before  # nothing changed: status, handled_at and archived_at kept
    assert [a["action"] for a in authed.get("/api/v1/audit").json()].count(action) == (
        1 if action == "acknowledge" else 0
    )


def test_escalated_older_than_12h_still_listed(
    authed: TestClient, ingest: Ingest, clock: FakeClock
) -> None:
    old = clock.now() - timedelta(hours=20)
    ingest.incident("esc-old", verdict="ALERT", started_at=old, updated_at=old)
    assert act(authed, "escalate", "esc-old", note="police called").status_code == 200
    rows = authed.get("/api/v1/incidents?status=escalated&limit=50").json()
    assert [r["incident_id"] for r in rows] == ["esc-old"]


def test_header_counts_use_each_site_window(app: FastAPI, ingest: Ingest, clock: FakeClock) -> None:
    """Windows go by the console's receive time (first_received_at), never started_at, which
    may be on a site's demo clock. warehouse-a has a 12 h window, retail-c 24 h."""
    t0 = clock.now()
    # Received at t0 (20 h before "now"), but its demo clock says it started just before now.
    demo = t0 + timedelta(hours=20) - timedelta(seconds=60)
    ingest.incident("wh-rx-old", verdict="REVIEW", started_at=demo, updated_at=demo)
    # Received at t0: outside warehouse-a's 12 h window, inside retail-c's 24 h window.
    ingest.incident("rc-rx", site="retail-c", verdict="REVIEW", camera="door")
    clock.advance(timedelta(hours=20).total_seconds())
    # Received now, but its clock says it started 30 h ago.
    past = clock.now() - timedelta(hours=30)
    ingest.incident("wh-rx-new", verdict="ALERT", camera="gate", started_at=past, updated_at=past)
    clock.advance(60)
    authed = TestClient(app)  # signed in now: the 12 h session started at t0 has ended
    assert login(authed).status_code == 303

    j = authed.get("/api/v1/metrics/noise?window=site").json()
    assert (j["alerts"], j["reviews"]) == (1, 1)  # wh-rx-new and rc-rx
    assert j["by_site"]["warehouse-a"]["alerts"] == 1
    assert j["by_site"]["retail-c"]["reviews"] == 1
    # The Noise vs alerts page keeps started_at and its fixed 12 h: only wh-rx-old counts.
    noise = authed.get("/api/v1/metrics/noise").json()
    assert (noise["alerts"], noise["reviews"]) == (0, 1)
    text = re.sub(r"<[^>]+>", "", authed.get("/").text)
    assert re.search(r"→ 1 alert · 1 review\b", text)


def test_header_counts_include_incident_received_exactly_now(
    authed: TestClient, ingest: Ingest, clock: FakeClock
) -> None:
    """The live window is [now - window, now]: incidents received at exactly now
    (the clock does not move) are counted."""
    ingest.incident("now-1", verdict="ALERT")  # first_received_at == clock.now()
    ingest.incident("now-2", site="retail-c", verdict="REVIEW", camera="door")
    j = authed.get("/api/v1/metrics/noise?window=site").json()
    assert (j["alerts"], j["reviews"]) == (1, 1)
    assert j["by_site"]["warehouse-a"]["alerts"] == 1
    text = re.sub(r"<[^>]+>", "", authed.get("/").text)
    assert re.search(r"→ 1 alert · 1 review\b", text)


def test_header_title_names_the_windows(authed: TestClient) -> None:
    m = re.search(r'<div class="tonight" title="([^"]*)">', authed.get("/").text)
    assert m is not None
    title = html.unescape(m.group(1))
    assert title == "Last 12 or 24 hours (each site's live window), all sites"


def test_handled_at_is_utc_iso(authed: TestClient, ingest: Ingest, clock: FakeClock) -> None:
    ingest.incident("a-1", verdict="ALERT")
    assert act(authed, "acknowledge", "a-1").status_code == 200
    (item,) = handled(authed)
    assert datetime.fromisoformat(item["handled_at"]).tzinfo is not None
    assert datetime.fromisoformat(item["handled_at"]).astimezone(UTC) == clock.now()
