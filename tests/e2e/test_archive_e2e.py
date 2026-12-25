"""Task A4: the Archive page (calendar with week, month and year views; read-only detail)."""

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Page, Response, Route, expect

from sitewatch.console.archive import ArchiveStatus
from sitewatch.console.db import Repository
from sitewatch.contracts import Verdict
from tests.e2e.support import OPERATOR_USER, SITES, Ingest, LiveServer
from tests.e2e.test_console_ui import TINY_JPEG, login
from tests.e2e.test_looks import LOOKS, SCAN_COLORS, SCAN_CONTRAST, set_look

pytestmark = pytest.mark.e2e

# support.NOW is 2026-12-22 05:40 UTC: Tuesday, Dec 22 has begun in New York (retail-c), so
# that is the calendar's today (the latest site-local date); Denver is still on Dec 21.
TODAY = "2026-12-22"
OLDEST = "2024-12-22"  # TODAY - 730 days
_ZONES = {sid: tz for sid, _name, _type, tz in SITES}
_STATUS = {"acknowledge": "acknowledged", "false_alarm": "false_alarm"}


def archive_incident(
    server: LiveServer,
    ingest: Ingest,
    day: str,
    local_time: str,
    *,
    site: str = "construction-b",
    camera: str = "yard",
    verdict: str = "ALERT",
    action: str = "acknowledge",
    reason: str | None = None,
    snapshot: bool = False,
    **over: object,
) -> str:
    """An incident handled and moved to the Archive, received at `local_time` on the site-local
    `day` (the mover's result, made directly: the fake clock cannot go back)."""
    iid = ingest.incident(site=site, camera=camera, verdict=verdict, **over)
    if snapshot:
        ingest.media(iid, "snapshot", TINY_JPEG, site=site)
    repo: Repository = server.app.state.repo
    if verdict != "DISMISSED":  # DISMISSED auto-closes on arrival
        repo.apply_guard_action(
            iid,
            action=action,
            new_status=_STATUS[action],
            actor=OPERATOR_USER,
            note="",
            reason=reason,
            seen_verdict=Verdict(verdict),
        )
    local = datetime.fromisoformat(f"{day}T{local_time}").replace(tzinfo=ZoneInfo(_ZONES[site]))
    received = local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
    repo._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE incidents SET local_day=?, first_received_at=? WHERE incident_id=?",
        (day, received, iid),
    )
    repo._conn.commit()  # pyright: ignore[reportPrivateUsage]
    assert repo.mark_archived(iid, {}, server.clock.now())
    return iid


def seed_archive(server: LiveServer, ingest: Ingest) -> dict[str, str]:
    a = archive_incident
    return {
        "alert": a(server, ingest, "2026-12-02", "22:42", snapshot=True,
                   reasons=["person in equipment yard after hours"]),
        "review": a(server, ingest, "2026-12-02", "23:05", site="retail-c", camera="entrance",
                    verdict="REVIEW", action="false_alarm", reason="lights/shadows",
                    reasons=["possible person, low confidence"]),
        "dismissed": a(server, ingest, "2026-12-02", "21:00", site="warehouse-a",
                       camera="dock", verdict="DISMISSED", reasons=["cat"]),
        "dec10": a(server, ingest, "2026-12-10", "02:15", site="warehouse-a", camera="door"),
        "nov": a(server, ingest, "2026-11-15", "20:30", site="retail-c", camera="entrance",
                 verdict="REVIEW"),
    }  # fmt: skip


def views(repo: Repository) -> int:
    return len(repo.list_audit(action="archive viewed"))


def open_archive(page: Page, url: str, query: str = "") -> None:
    page.goto(f"{url}/archive{query}")
    expect(page.locator("#calendar [data-day]").first).to_be_visible()


def cell(page: Page, day: str):  # type: ignore[no-untyped-def]
    return page.locator(f'#calendar [data-day="{day}"]')


def meets_the_look(page: Page, look: str, where: str) -> None:
    """AA text contrast; in Control room, amber only for REVIEW and red only for ALERT fills."""
    page.evaluate("document.fonts.ready.then(() => true)")
    assert page.evaluate(SCAN_CONTRAST)["bad"] == [], (where, look)
    if look == "control-room":
        assert page.evaluate(SCAN_COLORS) == [], where


def no_action_buttons(page: Page) -> None:
    for name in ("Acknowledge", "Escalate", "False alarm"):
        expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)


@pytest.mark.parametrize("look", LOOKS)
def test_archive_month_week_year_views(
    page: Page, server: LiveServer, ingest: Ingest, look: str
) -> None:
    ids = seed_archive(server, ingest)
    repo: Repository = server.app.state.repo
    set_look(page, server.url, look)
    login(page, server.url)
    nav = page.get_by_role("navigation", name="Main").get_by_role("link", name="Archive")
    nav.click()
    expect(page).to_have_url(f"{server.url}/archive")
    expect(page.locator("#status-strip h1")).to_have_text("Archive")
    expect(nav).to_have_attribute("aria-current", "page")

    # Month is the default, on the current month; badges count ALERT and REVIEW in words.
    expect(page.get_by_role("button", name="Month", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#cal-title")).to_have_text("December 2026")
    dec2 = cell(page, "2026-12-02")
    expect(dec2).to_contain_text("1 ALERT")
    expect(dec2).to_contain_text("1 REVIEW")
    expect(dec2).to_have_attribute("aria-label", re.compile(r"^Wed, Dec 2: 1 ALERT, 1 REVIEW"))
    expect(cell(page, "2026-12-10")).to_contain_text("1 ALERT")
    expect(cell(page, "2026-12-03").locator(".vchip")).to_have_count(0)
    expect(cell(page, TODAY)).to_contain_text("Today")
    # Navigation stops at today.
    expect(page.locator("#cal-next")).to_be_disabled()
    expect(cell(page, "2026-12-23")).to_be_disabled()
    expect(page.locator("#cal-prev")).to_be_enabled()

    # Clicking a day with a badge lists its incidents; dismissed ones only on request.
    dec2.click()
    expect(dec2).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("day-title")).to_have_text("Wed, Dec 2 · All sites · 2 incidents")
    rows = page.get_by_test_id("day-row")
    expect(rows).to_have_count(2)
    # In arrival order: 11:05 PM EST (04:05 UTC) came in before 10:42 PM MST (05:42 UTC).
    expect(rows.nth(0)).to_contain_text("11:05 PM EST")
    expect(rows.nth(0)).to_contain_text(f"False alarm: lights/shadows · by {OPERATOR_USER}")
    alert_row = rows.nth(1)
    expect(alert_row).to_contain_text("10:42 PM MST")
    expect(alert_row).to_contain_text("Construction B")
    expect(alert_row).to_contain_text("ALERT")
    expect(alert_row).to_contain_text(f"Acknowledged by {OPERATOR_USER}")
    page.get_by_label("Show dismissed").check()
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("Auto-closed")
    expect(page.get_by_test_id("day-title")).to_have_text("Wed, Dec 2 · All sites · 3 incidents")
    page.get_by_label("Show dismissed").uncheck()
    expect(rows).to_have_count(2)

    # Site filter: one site's days and list.
    page.get_by_label("Site", exact=True).select_option(label="Retail C")
    expect(dec2).not_to_contain_text("ALERT")
    expect(dec2).to_contain_text("1 REVIEW")
    expect(rows).to_have_count(1)
    expect(page.get_by_test_id("day-title")).to_have_text("Wed, Dec 2 · Retail C · 1 incident")
    page.get_by_label("Site", exact=True).select_option(label="All sites")
    expect(rows).to_have_count(2)

    # The opened detail is read-only: photo, clip tab, reasons, history and no actions.
    assert views(repo) == 0
    alert_row.click()
    detail = page.get_by_test_id("archive-detail")
    expect(detail).to_contain_text("Construction B")
    expect(detail).to_contain_text("person in equipment yard after hours")
    expect(detail.get_by_role("img", name=re.compile("Snapshot"))).to_be_visible()
    expect(detail.get_by_role("tab", name="Clip")).to_be_visible()
    expect(detail.get_by_test_id("history")).to_contain_text("Acknowledged")
    expect(detail.get_by_test_id("history")).to_contain_text(OPERATOR_USER)
    expect(detail.get_by_test_id("evidence-slot")).to_have_count(1)
    no_action_buttons(page)
    expect(page.get_by_test_id("archived-badge")).to_have_text("Archived")
    assert views(repo) == 1
    detail.get_by_role("tab", name="Clip").click()
    expect(detail).to_contain_text("No clip")
    assert views(repo) == 1  # switching tabs is not another view
    expect(page).to_have_url(re.compile(rf"incident={ids['alert']}"))
    meets_the_look(page, look, "month")

    # Week: seven days, with that week's incidents listed per day.
    page.get_by_role("button", name="Week", exact=True).click()
    expect(page.get_by_role("button", name="Week", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator("#cal-title")).to_have_text("Nov 29 – Dec 5, 2026")
    expect(page.locator("#calendar .week-day")).to_have_count(7)
    wed = page.locator('#calendar .week-day[data-day="2026-12-02"]')
    expect(wed).to_contain_text("Wed, Dec 2")
    expect(wed.get_by_test_id("day-row")).to_have_count(2)
    expect(wed).to_contain_text("10:42 PM MST")
    expect(page.locator('#calendar .week-day[data-day="2026-12-03"]')).to_contain_text(
        "No incidents"
    )
    page.locator("#cal-next").click()
    expect(page.locator("#cal-title")).to_have_text("Dec 6 – 12, 2026")
    expect(page.locator('#calendar .week-day[data-day="2026-12-10"]')).to_contain_text("2:15 AM")
    meets_the_look(page, look, "week")

    # Year: twelve small months, days shaded by count, with the counts in words.
    page.get_by_role("button", name="Year", exact=True).click()
    expect(page.locator("#cal-title")).to_have_text("2026")
    expect(page.locator("#calendar .mini")).to_have_count(12)
    expect(page.locator("#calendar .mini h3").first).to_have_text("January")
    y2 = cell(page, "2026-12-02")
    expect(y2).to_have_class(re.compile(r"\blvl-1\b"))
    expect(y2).to_have_attribute("aria-label", re.compile(r"Wed, Dec 2: 1 ALERT, 1 REVIEW"))
    expect(cell(page, "2026-12-03")).not_to_have_class(re.compile(r"\blvl-"))
    expect(page.locator("#cal-next")).to_be_disabled()
    cell(page, "2026-11-15").click()
    expect(page.get_by_test_id("day-title")).to_contain_text("Sun, Nov 15")
    expect(page.get_by_test_id("day-row")).to_have_count(1)
    meets_the_look(page, look, "year")

    # Navigation stops at the oldest kept day (today - 730 days).
    open_archive(page, server.url, f"?day={OLDEST}")
    expect(page.locator("#cal-title")).to_have_text("December 2024")
    expect(page.locator("#cal-prev")).to_be_disabled()
    expect(page.locator("#cal-next")).to_be_enabled()
    expect(cell(page, "2024-12-21")).to_be_disabled()
    expect(cell(page, OLDEST)).to_be_enabled()
    expect(page.locator("#kept-range")).to_have_text("Kept from Sun, Dec 22, 2024")
    page.get_by_role("button", name="Year", exact=True).click()
    expect(page.locator("#cal-title")).to_have_text("2024")
    expect(page.locator("#cal-prev")).to_be_disabled()
    assert len(repo.list_audit(action="archive viewed")) == 1


def test_archive_link_opens_day_and_incident(
    page: Page, server: LiveServer, ingest: Ingest
) -> None:
    """The Alerts page's "Moved to the Archive" link. The server audits every look at an
    archived incident, but once per operator and incident in 10 minutes: the Alerts page's
    re-fetches, then the Archive page's detail and history, give exactly one row."""
    repo: Repository = server.app.state.repo
    iid = ingest.incident(verdict="ALERT", camera="yard")
    login(page, server.url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Acknowledge").click()
    page.get_by_test_id("handled-row").click()
    expect(page.get_by_test_id("detail")).to_contain_text("Acknowledged")
    assert repo.mark_archived(iid, {}, server.clock.now())
    repo.add_audit("system", "archive moved", None, {"count": 1, "incident_ids": [iid]})
    note = page.get_by_test_id("archived-note")
    expect(note).to_contain_text("Moved to the Archive")

    # More live updates for the same incident: wait for the detail re-fetch itself.
    def detail_get(r: Response) -> bool:
        return r.request.method == "GET" and r.url.endswith(f"/api/v1/incidents/{iid}")

    with page.expect_response(detail_get) as refetch:
        repo.add_audit("system", "archive moved", None, {"count": 1, "incident_ids": [iid]})
    assert refetch.value.ok
    rows = repo.list_audit(action="archive viewed")
    assert [(r["actor"], r["incident_id"]) for r in rows] == [(OPERATOR_USER, iid)]

    note.get_by_role("link", name="Open it in the Archive").click()
    expect(page).to_have_url(re.compile(r"/archive\?day=2026-12-21&site=construction-b&"))
    expect(page.locator("#cal-title")).to_have_text("December 2026")
    expect(cell(page, "2026-12-21")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_label("Site", exact=True)).to_have_value("construction-b")
    expect(page.get_by_test_id("day-row")).to_have_count(1)
    expect(page.get_by_test_id("day-row")).to_have_attribute("aria-current", "true")
    expect(page.get_by_test_id("archive-detail")).to_contain_text("Construction B")
    expect(page.get_by_test_id("history")).to_contain_text("Acknowledged")
    no_action_buttons(page)
    rows = repo.list_audit(action="archive viewed")
    assert [(r["actor"], r["incident_id"]) for r in rows] == [(OPERATOR_USER, iid)]


class StubMover:
    def __init__(self, status: ArchiveStatus) -> None:
        self._status = status

    def status(self) -> ArchiveStatus:
        return self._status


def test_archive_failure_banner(page: Page, server: LiveServer) -> None:
    now = server.clock.now()
    server.app.state.archive = StubMover(ArchiveStatus(now, None, 1_234_567_890))
    login(page, server.url)
    open_archive(page, server.url)
    expect(page.get_by_test_id("space-used")).to_have_text("Space used: 1.2 GB")
    expect(page.get_by_test_id("archive-banner")).to_be_hidden()

    server.app.state.archive = StubMover(ArchiveStatus(now, "Permission denied", 52_400))
    page.reload()
    banner = page.get_by_test_id("archive-banner")
    expect(banner).to_be_visible()
    expect(banner).to_have_text("Archive moves are failing: Permission denied")
    expect(banner).to_have_attribute("role", "alert")
    expect(page.get_by_test_id("space-used")).to_have_text("Space used: 52.4 KB")


def fail(route: Route) -> None:
    route.fulfill(status=503, content_type="application/json", body='{"detail": "busy"}')


def test_failed_period_load_shows_error_and_retry(
    page: Page, server: LiveServer, ingest: Ingest
) -> None:
    seed_archive(server, ingest)
    login(page, server.url)
    open_archive(page, server.url)
    expect(cell(page, "2026-12-02")).to_contain_text("1 ALERT")

    days = re.compile(r".*/api/v1/archive/days\?.*")
    page.route(days, fail)
    page.locator("#cal-prev").click()
    expect(page.locator("#cal-title")).to_have_text("November 2026")
    error = page.get_by_test_id("calendar-error")
    expect(error).to_have_text(re.compile(r"^Couldn't load this period\.\s*Retry$"))
    expect(error).to_have_attribute("role", "alert")
    # The old period's counts never sit under the new title.
    expect(page.locator("#calendar [data-day]")).to_have_count(0)
    expect(page.locator("#calendar .vchip")).to_have_count(0)
    error.get_by_role("button", name="Retry").click()  # still failing: the error stays
    expect(error).to_be_visible()

    page.unroute(days)
    page.get_by_test_id("calendar-error").get_by_role("button", name="Retry").click()
    expect(page.get_by_test_id("calendar-error")).to_have_count(0)
    expect(cell(page, "2026-11-15")).to_contain_text("1 REVIEW")
    expect(cell(page, "2026-12-02")).to_have_count(0)


def test_failed_week_day_shows_its_own_error(
    page: Page, server: LiveServer, ingest: Ingest
) -> None:
    seed_archive(server, ingest)
    login(page, server.url)
    one_day = re.compile(r".*/api/v1/archive/day/2026-12-02\?.*")
    page.route(one_day, fail)
    page.goto(f"{server.url}/archive?day=2026-12-02&view=week")
    expect(page.locator("#cal-title")).to_have_text("Nov 29 – Dec 5, 2026")
    wed = page.locator('#calendar .week-day[data-day="2026-12-02"]')
    error = wed.get_by_test_id("day-error")
    expect(error).to_contain_text("Couldn't load this day.")
    # The rest of the week is still there.
    expect(page.locator("#calendar .week-day")).to_have_count(7)
    expect(page.locator('#calendar .week-day[data-day="2026-12-03"]')).to_contain_text(
        "No incidents"
    )
    expect(wed).to_contain_text("1 ALERT")  # the day's badges came from the counts
    page.unroute(one_day)
    error.get_by_role("button", name="Retry").click()
    expect(wed.get_by_test_id("day-row")).to_have_count(2)
    expect(wed.get_by_test_id("day-error")).to_have_count(0)


@pytest.mark.parametrize("view", ["week", "month", "year"])
def test_show_dismissed_works_in_every_view(
    page: Page, server: LiveServer, ingest: Ingest, view: str
) -> None:
    seed_archive(server, ingest)
    login(page, server.url)
    open_archive(page, server.url, f"?day=2026-12-02&view={view}")
    toggle = page.get_by_label("Show dismissed")
    expect(toggle).to_be_visible()
    rows = (
        page.locator('#calendar .week-day[data-day="2026-12-02"]').get_by_test_id("day-row")
        if view == "week"
        else page.get_by_test_id("day-list").get_by_test_id("day-row")
    )
    expect(rows).to_have_count(2)
    toggle.check()
    expect(rows).to_have_count(3)
    expect(rows.filter(has_text="Auto-closed")).to_have_count(1)
    toggle.uncheck()
    expect(rows).to_have_count(2)
