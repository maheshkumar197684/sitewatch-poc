"""Task A4: the Archive page's APIs (calendar days, day list, status) and the view audit."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.archive import ArchiveStatus
from sitewatch.console.db import Repository
from sitewatch.console.operator_api import audit_archived_access
from sitewatch.contracts import Verdict
from tests.conftest import FakeClock
from tests.console.test_operator_api import Ingest, login

# conftest: every site is in UTC and the clock starts at 2026-12-21 23:00 UTC.
TODAY = "2026-12-21"
OLDEST = "2024-12-21"  # TODAY - 730 days

HANDLED_KEYS = {
    "incident_id", "site_id", "site_name", "camera", "verdict", "status", "reason",
    "handled_at", "handled_by", "description",
}  # fmt: skip


@pytest.fixture
def authed(app: FastAPI) -> TestClient:
    c = TestClient(app)
    assert login(c).status_code == 303
    return c


@pytest.fixture
def ingest(client: TestClient, hdr: Any) -> Ingest:
    return Ingest(client, hdr)


class Archived:
    """Puts archived incidents on given site-local days, as the mover leaves them."""

    def __init__(self, ingest: Ingest, repo: Repository, clock: FakeClock) -> None:
        self.ingest, self.repo, self.clock = ingest, repo, clock

    def add(
        self,
        iid: str,
        day: str,
        verdict: str = "ALERT",
        *,
        site: str = "warehouse-a",
        at: str = "22:00",
        action: str = "acknowledge",
        reason: str | None = None,
        archive: bool = True,
        existing: bool = False,
    ) -> None:
        if not existing:  # existing: already ingested (with media) by the test
            self.ingest.incident(iid, site=site, verdict=verdict, camera=f"cam-{iid}")
        if verdict != "DISMISSED":  # DISMISSED auto-closes on arrival
            status = {"acknowledge": "acknowledged", "false_alarm": "false_alarm"}[action]
            self.repo.apply_guard_action(
                iid,
                action=action,
                new_status=status,
                actor="op",
                note="",
                reason=reason,
                seen_verdict=Verdict(verdict),
            )
        received = datetime.fromisoformat(f"{day}T{at}:00+00:00")
        self.repo._conn.execute(  # pyright: ignore[reportPrivateUsage]
            "UPDATE incidents SET local_day=?, first_received_at=? WHERE incident_id=?",
            (day, received.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00"), iid),
        )
        self.repo._conn.commit()  # pyright: ignore[reportPrivateUsage]
        if archive:
            assert self.repo.mark_archived(iid, {}, self.clock.now())


@pytest.fixture
def archived(ingest: Ingest, repo: Repository, clock: FakeClock) -> Archived:
    return Archived(ingest, repo, clock)


def days(c: TestClient, query: str) -> list[dict[str, Any]]:
    r = c.get(f"/api/v1/archive/days?{query}")
    assert r.status_code == 200, r.text
    return r.json()["days"]


def day_items(c: TestClient, day: str, query: str = "") -> list[dict[str, Any]]:
    r = c.get(f"/api/v1/archive/day/{day}{query}")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def viewed(repo: Repository) -> list[dict[str, Any]]:
    return repo.list_audit(action="archive viewed")


def test_days_counts_by_verdict_and_site(authed: TestClient, archived: Archived) -> None:
    archived.add("a-1", "2026-12-02")
    archived.add("a-2", "2026-12-02", at="23:30")
    archived.add("r-1", "2026-12-02", "REVIEW", action="false_alarm", reason="animal")
    archived.add("d-1", "2026-12-02", "DISMISSED")
    archived.add("r-2", "2026-12-02", "REVIEW", site="retail-c")
    archived.add("a-3", "2026-12-10", site="retail-c")
    archived.add("live-1", "2026-12-02", archive=False)  # still live: not in the Archive

    q = "from=2026-12-01&to=2026-12-31"
    assert days(authed, q) == [
        {"day": "2026-12-02", "alert": 2, "review": 2, "dismissed": 1},
        {"day": "2026-12-10", "alert": 1, "review": 0, "dismissed": 0},
    ]
    assert days(authed, q + "&site=warehouse-a") == [
        {"day": "2026-12-02", "alert": 2, "review": 1, "dismissed": 1},
    ]
    assert days(authed, q + "&site=retail-c") == [
        {"day": "2026-12-02", "alert": 0, "review": 1, "dismissed": 0},
        {"day": "2026-12-10", "alert": 1, "review": 0, "dismissed": 0},
    ]
    assert days(authed, "from=2026-12-03&to=2026-12-09") == []
    assert days(authed, q + "&site=nowhere") == []


def test_days_range_clamped_and_capped(authed: TestClient, archived: Archived) -> None:
    assert (date.fromisoformat(TODAY) - date.fromisoformat(OLDEST)).days == 730
    archived.add("kept", OLDEST)
    archived.add("too-old", "2024-12-20")  # past the kept range (the mover removes it)

    assert [d["day"] for d in days(authed, "from=2024-12-01&to=2024-12-31")] == [OLDEST]
    # The cap is checked after clamping: a long-ago start is fine.
    assert [d["day"] for d in days(authed, "from=2000-01-01&to=2025-01-31")] == [OLDEST]
    assert days(authed, "from=2025-06-01&to=2026-06-01") == []  # 366 days: allowed
    for bad in (
        "from=2025-06-01&to=2026-06-02",  # 367 days
        "from=2026-12-10&to=2026-12-01",  # backwards
        "from=2026-12-01",  # to missing
    ):
        assert authed.get(f"/api/v1/archive/days?{bad}").status_code == 422, bad


def test_day_list_hides_dismissed_by_default(authed: TestClient, archived: Archived) -> None:
    archived.add("r-1", "2026-12-02", "REVIEW", at="23:05", action="false_alarm",
                 reason="lights/shadows")  # fmt: skip
    archived.add("a-1", "2026-12-02", at="22:42")
    archived.add("d-1", "2026-12-02", "DISMISSED", at="22:50")
    archived.add("rc-1", "2026-12-02", "REVIEW", site="retail-c", at="21:00")
    archived.add("other-day", "2026-12-03")
    archived.add("live-1", "2026-12-02", archive=False)

    items = day_items(authed, "2026-12-02")
    assert [i["incident_id"] for i in items] == ["rc-1", "a-1", "r-1"]  # by time
    a1 = items[1]
    assert HANDLED_KEYS <= set(a1)
    assert a1["status"] == "acknowledged" and a1["handled_by"] == "op"
    assert a1["site_name"] == "warehouse-a" and a1["camera"] == "cam-a-1"
    assert a1["verdict"] == "ALERT" and a1["reason"] is None
    assert a1["first_received_at"] == "2026-12-02T22:42:00+00:00"
    assert items[2]["status"] == "false_alarm" and items[2]["reason"] == "lights/shadows"

    with_dismissed = day_items(authed, "2026-12-02", "?dismissed=1")
    assert [i["incident_id"] for i in with_dismissed] == ["rc-1", "a-1", "d-1", "r-1"]
    d1 = with_dismissed[2]
    assert d1["status"] == "auto_closed" and d1["handled_by"] is None
    assert [i["incident_id"] for i in day_items(authed, "2026-12-02", "?dismissed=0")] == [
        "rc-1", "a-1", "r-1",
    ]  # fmt: skip
    site_items = day_items(authed, "2026-12-02", "?site=warehouse-a&dismissed=1")
    assert [i["incident_id"] for i in site_items] == ["a-1", "d-1", "r-1"]
    assert day_items(authed, "2026-12-04") == []


def test_viewing_archived_incident_is_audited(
    authed: TestClient, archived: Archived, repo: Repository
) -> None:
    archived.add("a-1", "2026-12-02")
    archived.add("live-1", "2026-12-02", archive=False)

    assert authed.get("/api/v1/incidents/live-1").status_code == 200
    assert authed.get("/api/v1/incidents/live-1/history").status_code == 200
    assert viewed(repo) == []  # live incidents are not "archive viewed"

    r = authed.get("/api/v1/incidents/a-1")
    assert r.status_code == 200 and r.json()["archived"] is True
    (row,) = viewed(repo)
    assert row["actor"] == "op" and row["incident_id"] == "a-1"


def test_one_view_row_for_detail_history_and_media(
    authed: TestClient, ingest: Ingest, archived: Archived, repo: Repository
) -> None:
    """One page view fetches the detail, the history, the snapshot and the clip (in range
    requests), and the Alerts page reloads the detail on live updates: one row in all."""
    ingest.incident("a-1", verdict="ALERT")
    ingest.media("a-1", "snapshot")
    ingest.media("a-1", "clip")
    archived.add("a-1", "2026-12-02", existing=True)
    for path in ("", "/history", "/snapshot", "/clip", "", ""):
        assert authed.get(f"/api/v1/incidents/a-1{path}").status_code == 200, path
    r = authed.get("/api/v1/incidents/a-1/clip", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206
    assert len(viewed(repo)) == 1


@pytest.mark.parametrize("path", ["/history", "/snapshot", "/clip"])
def test_media_and_history_alone_are_a_view(
    authed: TestClient, ingest: Ingest, archived: Archived, repo: Repository, path: str
) -> None:
    ingest.incident("a-1", verdict="ALERT")
    ingest.media("a-1", "snapshot")
    ingest.media("a-1", "clip")
    archived.add("a-1", "2026-12-02", existing=True)
    assert authed.get(f"/api/v1/incidents/a-1{path}").status_code == 200
    (row,) = viewed(repo)
    assert row["actor"] == "op" and row["incident_id"] == "a-1"


def test_view_again_after_ten_minutes_is_a_new_row(
    authed: TestClient, archived: Archived, repo: Repository, clock: FakeClock
) -> None:
    archived.add("a-1", "2026-12-02")
    assert authed.get("/api/v1/incidents/a-1").status_code == 200
    clock.advance(9 * 60 + 59)
    assert authed.get("/api/v1/incidents/a-1").status_code == 200
    assert len(viewed(repo)) == 1
    clock.advance(1)  # 10 minutes after the first view
    assert authed.get("/api/v1/incidents/a-1").status_code == 200
    assert len(viewed(repo)) == 2


def test_each_operator_gets_its_own_row(archived: Archived, repo: Repository) -> None:
    archived.add("a-1", "2026-12-02")
    archived.add("a-2", "2026-12-02")
    inc = repo.get_incident("a-1")
    assert inc is not None
    now = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)
    assert audit_archived_access(repo, "op", inc, now) is True
    assert audit_archived_access(repo, "op", inc, now) is False
    assert audit_archived_access(repo, "supervisor", inc, now) is True
    other = repo.get_incident("a-2")
    assert other is not None
    assert audit_archived_access(repo, "op", other, now) is True  # per incident too
    rows = [(r["actor"], r["incident_id"]) for r in viewed(repo)]
    assert sorted(rows) == [("op", "a-1"), ("op", "a-2"), ("supervisor", "a-1")]
    live = repo.get_incident  # an incident that is not archived writes nothing
    archived.add("live-1", "2026-12-02", archive=False)
    live_inc = live("live-1")
    assert live_inc is not None
    assert audit_archived_access(repo, "op", live_inc, now) is False


@pytest.mark.parametrize(
    "query", ["?refresh=1", "?refresh=true", "?view=0", "?audit=0", "?silent=1"]
)
def test_client_cannot_suppress_the_view_row(
    authed: TestClient, archived: Archived, repo: Repository, query: str
) -> None:
    archived.add("a-1", "2026-12-02")
    for path in ("", "/history"):
        assert authed.get(f"/api/v1/incidents/a-1{path}{query}").status_code == 200
    assert len(viewed(repo)) == 1


def test_incident_history_is_the_action_trail(
    authed: TestClient, archived: Archived, repo: Repository
) -> None:
    archived.add("a-1", "2026-12-02")
    repo.add_audit("system", "archive moved", None, {"count": 1, "incident_ids": ["a-1"]})
    assert authed.get("/api/v1/incidents/a-1").status_code == 200  # an "archive viewed" row
    r = authed.get("/api/v1/incidents/a-1/history")
    assert r.status_code == 200
    items = r.json()["items"]
    actions = [i["action"] for i in items]
    assert actions == ["incident created", "acknowledge"]  # oldest first; no view rows
    assert items[1]["actor"] == "op"
    assert datetime.fromisoformat(items[1]["at"]).tzinfo is not None
    assert authed.get("/api/v1/incidents/nope/history").status_code == 404


class StubMover:
    def __init__(self, status: ArchiveStatus) -> None:
        self._status = status

    def status(self) -> ArchiveStatus:
        return self._status


def test_status_reports_error_and_bytes(app: FastAPI, authed: TestClient) -> None:
    at = datetime(2026, 12, 21, 22, 55, tzinfo=UTC)
    app.state.archive = StubMover(ArchiveStatus(at, "Permission denied", 1_234_567_890))
    r = authed.get("/api/v1/archive/status")
    assert r.status_code == 200
    assert r.json() == {
        "bytes_used": 1_234_567_890,
        "last_error": "Permission denied",
        "last_pass_at": at.isoformat(),
        "oldest_day": OLDEST,
        "today": TODAY,
    }
    app.state.archive = StubMover(ArchiveStatus(None, None, 0))
    j = authed.get("/api/v1/archive/status").json()
    assert j["last_error"] is None and j["last_pass_at"] is None and j["bytes_used"] == 0


def test_today_is_the_latest_site_local_date(
    app: FastAPI, authed: TestClient, repo: Repository, clock: FakeClock
) -> None:
    # 23:00 UTC is already the next day in Tokyo: the calendar may show that day too.
    sites = {s["site_id"]: s for s in repo.list_sites()}
    assert sites  # conftest sites, all UTC
    repo._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE sites SET timezone='Asia/Tokyo' WHERE site_id='retail-c'"
    )
    repo._conn.commit()  # pyright: ignore[reportPrivateUsage]
    j = authed.get("/api/v1/archive/status").json()
    assert j["today"] == "2026-12-22" and j["oldest_day"] == "2024-12-22"
    assert clock.now() == datetime(2026, 12, 21, 23, 0, tzinfo=UTC)


def test_archive_apis_require_session(client: TestClient) -> None:
    for path in (
        "/api/v1/archive/days?from=2026-12-01&to=2026-12-31",
        "/api/v1/archive/day/2026-12-02",
        "/api/v1/archive/status",
        "/api/v1/incidents/a-1/history",
    ):
        assert client.get(path).status_code == 401, path
    r = client.get("/archive", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_bad_day_format_is_422(authed: TestClient) -> None:
    for path in (
        "/api/v1/archive/day/2026-13-01",
        "/api/v1/archive/day/12-02-2026",
        "/api/v1/archive/day/1765000000",
        "/api/v1/archive/day/2026-12-2",
        "/api/v1/archive/day/2026-12-02?dismissed=2",
        "/api/v1/archive/days?from=2026-12-1&to=2026-12-31",
        "/api/v1/archive/days?from=2026-12-01&to=yesterday",
        "/api/v1/archive/days?from=2026-02-30&to=2026-03-31",
    ):
        assert authed.get(path).status_code == 422, path


def test_archive_page_renders(authed: TestClient) -> None:
    r = authed.get("/archive?day=2026-12-02&site=warehouse-a&incident=a-1")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    text = r.text
    assert '<a href="/archive" aria-current="page">Archive</a>' in text
    assert text.index(">Audit</a>") < text.index(">Archive</a>") < text.index(">Results</a>")
    assert '<script src="/static/js/archive.js" defer></script>' in text
    assert "<script>" not in text and "style=" not in text
    assert 'id="archive-banner"' in text


def test_old_archive_day_counts_ignore_clock_advance(
    app: FastAPI, archived: Archived, clock: FakeClock
) -> None:
    """Days are the stored local_day: they never move, even when today does."""
    archived.add("a-1", "2026-12-02")
    clock.advance(timedelta(days=3).total_seconds())
    c = TestClient(app)
    assert login(c).status_code == 303
    assert days(c, "from=2026-12-01&to=2026-12-31") == [
        {"day": "2026-12-02", "alert": 1, "review": 0, "dismissed": 0},
    ]
