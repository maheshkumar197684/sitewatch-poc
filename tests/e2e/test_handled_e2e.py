"""Task A3: the Alerts page's "Recently handled" list and the escalated list without a window."""

import re

import pytest
from playwright.sync_api import Locator, Page, expect

from sitewatch.console.db import Outcome
from sitewatch.contracts import Verdict
from tests.e2e.support import OPERATOR_USER, Ingest, LiveServer
from tests.e2e.test_console_ui import login
from tests.e2e.test_looks import LOOKS, set_look

pytestmark = pytest.mark.e2e


def handled_rows(page: Page) -> Locator:
    return page.get_by_test_id("handled-row")


@pytest.mark.parametrize("look", LOOKS)
def test_recently_handled_shows_after_acknowledge(
    page: Page, console_url: str, ingest: Ingest, look: str
) -> None:
    iid = ingest.incident(verdict="ALERT", camera="yard")
    ingest.incident(verdict="REVIEW", camera="gate", site="retail-c")
    set_look(page, console_url, look)
    login(page, console_url)
    expect(page.get_by_role("heading", name="Recently handled")).to_be_visible()
    expect(page.get_by_test_id("handled-empty")).to_have_text("Nothing handled in this window.")

    page.locator(f'.qrow[data-id="{iid}"]').click()
    page.get_by_role("button", name="Acknowledge").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("Acknowledged")
    row = handled_rows(page)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Acknowledged")
    expect(row).to_contain_text(OPERATOR_USER)
    expect(row).to_contain_text("Construction B")
    expect(row).to_contain_text(re.compile(r"\d{1,2}:\d{2} (AM|PM)"))
    expect(page.get_by_test_id("handled-count")).to_have_text("1")

    # Opened from the list, the detail is the normal one, without action buttons.
    page.get_by_test_id("queue-row").first.click()
    expect(page.get_by_role("button", name="Acknowledge")).to_be_visible()
    row.click()
    expect(page.get_by_test_id("detail")).to_contain_text("Construction B")
    expect(page.get_by_test_id("detail")).to_contain_text("Acknowledged")
    expect(page.get_by_role("button", name="Acknowledge")).to_be_hidden()
    expect(page.get_by_role("button", name="Escalate")).to_be_hidden()
    expect(page.get_by_role("button", name="False alarm")).to_be_hidden()
    expect(row).to_have_attribute("aria-current", "true")


def test_false_alarm_row_shows_reason(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.incident(verdict="REVIEW", camera="gate", site="retail-c")
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("lights/shadows")
    page.get_by_role("button", name="Confirm").click()
    row = handled_rows(page)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("False alarm: lights/shadows")
    expect(row).to_contain_text(OPERATOR_USER)


def test_escalated_older_than_12h_still_listed(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.incident(verdict="ALERT", camera="yard", ago_s=20 * 3600)
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Escalate").click()
    page.get_by_label("Note").fill("Police called")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("queue-row")).to_have_count(0)
    expect(page.get_by_test_id("escalated-row")).to_have_count(1)


def test_selected_incident_moved_to_archive(
    page: Page, console_url: str, ingest: Ingest, server: LiveServer
) -> None:
    iid = ingest.incident(verdict="ALERT", camera="yard")
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Acknowledge").click()
    handled_rows(page).click()
    expect(page.get_by_test_id("detail")).to_contain_text("Acknowledged")
    # The mover archives it, as a pass does once the window has passed. (Moving the fake clock
    # past the window would also end the 12 h session, so the move is made directly.)
    repo = server.app.state.repo
    assert repo.mark_archived(iid, {}, server.clock.now())
    repo.add_audit("system", "archive moved", None, {"count": 1, "incident_ids": [iid]})
    note = page.get_by_test_id("archived-note")
    expect(note).to_contain_text("Moved to the Archive")
    link = note.get_by_role("link")
    expect(link).to_have_attribute("href", re.compile(rf"^/archive\?.*incident={iid}"))
    # The detail stays visible, still without action buttons, and the row leaves the list.
    expect(page.get_by_test_id("detail")).to_contain_text("Construction B")
    expect(page.get_by_role("button", name="Acknowledge")).to_be_hidden()
    expect(handled_rows(page)).to_have_count(0)
    expect(page.get_by_test_id("handled-empty")).to_be_visible()


def test_escalated_list_has_no_cap(
    page: Page, console_url: str, ingest: Ingest, server: LiveServer
) -> None:
    """Every escalated incident is listed, more than one page of the API's default limit."""
    repo = server.app.state.repo
    for i in range(130):
        iid = ingest.incident(verdict="ALERT", camera="yard", ago_s=60 + i)
        outcome, _ = repo.apply_guard_action(
            iid, action="escalate", new_status="escalated", actor=OPERATOR_USER,
            note="Police called", reason=None, seen_verdict=Verdict.ALERT,
        )  # fmt: skip
        assert outcome is Outcome.OK
    login(page, console_url)
    expect(page.get_by_test_id("escalated-row")).to_have_count(130)
    expect(page.locator("#escalated-count")).to_have_text("130")
