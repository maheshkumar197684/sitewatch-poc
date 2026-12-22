"""Guard console UI, driven in a real browser against a live console fed by the ingest API."""

import re

import pytest
from playwright.sync_api import Page, Request, Route, expect

from tests.e2e.support import OPERATOR_PASSWORD, OPERATOR_USER, Ingest, Seeded

pytestmark = pytest.mark.e2e

PAGES = ["/", "/noise", "/results", "/audit", "/next-phase"]


def login(page: Page, console_url: str) -> None:
    page.goto(f"{console_url}/login")
    page.get_by_label("User").fill(OPERATOR_USER)
    page.get_by_label("Password").fill(OPERATOR_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page).to_have_url(f"{console_url}/")
    # The queue is live once the event stream is open.
    expect(page.get_by_test_id("live-indicator")).to_have_text("LIVE")


def test_new_alert_appears_live_without_reload(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    login(page, console_url)
    ingest.incident(verdict="ALERT", camera="con_yard")
    expect(page.get_by_test_id("queue-row").first).to_contain_text("con_yard", timeout=5000)
    expect(page.get_by_test_id("queue-row").first).to_contain_text("ALERT")


def test_false_alarm_flow(page: Page, console_url: str, seeded: Seeded) -> None:
    login(page, console_url)
    expect(page.get_by_test_id("queue-row")).to_have_count(seeded.open_count)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("insect/spider")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("queue-row")).to_have_count(seeded.open_count - 1)
    expect(page.get_by_test_id("action-feedback")).to_contain_text("False alarm")


def test_noise_header_numbers(page: Page, console_url: str, seeded: Seeded) -> None:
    login(page, console_url)
    expect(page.get_by_test_id("noise-header")).to_have_text(
        re.compile(r"\d+ motion triggers → \d+ alerts")
    )
    # 113 seeded triggers, 2 alerts, 2 review.
    expect(page.get_by_test_id("noise-header")).to_contain_text(
        "113 motion triggers → 2 alerts · 2 review"
    )


def test_header_counts_update_live(page: Page, console_url: str, ingest: Ingest) -> None:
    login(page, console_url)
    expect(page.get_by_test_id("noise-header")).to_contain_text("0 motion triggers → 0 alerts")
    ingest.incident(verdict="ALERT")
    ingest.motion("construction-b", "yard", 3)
    expect(page.get_by_test_id("noise-header")).to_contain_text("3 motion triggers → 1 alert ·")


def test_offline_site_and_config_error_visible(
    page: Page, console_url: str, seeded_offline_with_error: Seeded
) -> None:
    login(page, console_url)
    care = page.get_by_test_id("site-row").filter(has_text="Care D")
    expect(care).to_contain_text("OFFLINE")
    warehouse = page.get_by_test_id("site-row").filter(has_text="Warehouse A")
    expect(warehouse).to_contain_text("Config error")
    expect(warehouse).to_contain_text("unknown zone 'loading_dock'")
    expect(warehouse).to_contain_text("1 of 2 cameras offline")
    construction = page.get_by_test_id("site-row").filter(has_text="Construction B")
    expect(construction).to_contain_text("Online")
    expect(construction).not_to_contain_text("OFFLINE")


def test_script_injection_in_note_is_escaped(page: Page, console_url: str, seeded: Seeded) -> None:
    dialogs: list[str] = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Escalate").click()
    page.get_by_label("Note").fill("<script>alert(1)</script>")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("Escalated")
    page.goto(f"{console_url}/audit")
    expect(page.get_by_test_id("audit-row").first).to_contain_text("<script>alert(1)</script>")
    assert dialogs == []


def test_injected_incident_text_renders_as_text(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    dialogs: list[str] = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    login(page, console_url)
    payload = '<img src=x onerror="alert(2)">'
    ingest.incident(verdict="ALERT", camera="cam<b>1</b>", reasons=[payload])
    row = page.get_by_test_id("queue-row").first
    expect(row).to_contain_text(payload)
    row.click()
    expect(page.get_by_test_id("detail")).to_contain_text(payload)
    expect(page.get_by_test_id("detail")).to_contain_text("cam<b>1</b>")
    assert page.locator("#queue img, #detail b").count() == 0
    assert dialogs == []


def test_unauthenticated_redirects_to_login(page: Page, console_url: str) -> None:
    for path in PAGES:
        page.goto(f"{console_url}{path}")
        expect(page).to_have_url(f"{console_url}/login")
    expect(page.get_by_role("button", name="Sign in")).to_be_visible()


def test_wrong_password_shows_message(page: Page, console_url: str) -> None:
    page.goto(f"{console_url}/login")
    page.get_by_label("User").fill(OPERATOR_USER)
    page.get_by_label("Password").fill("nope")
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("alert")).to_contain_text("Wrong user name or password")
    expect(page).to_have_url(f"{console_url}/login")


def test_ui_action_is_same_origin_and_succeeds(
    page: Page, console_url: str, seeded: Seeded
) -> None:
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    with page.expect_response(re.compile(r"/api/v1/incidents/.+/actions$")) as info:
        page.get_by_role("button", name="Acknowledge").click()
    response = info.value
    assert response.status == 200
    headers = response.request.all_headers()
    assert headers["origin"] == console_url
    assert headers.get("sec-fetch-site") == "same-origin"
    expect(page.get_by_test_id("queue-row")).to_have_count(seeded.open_count - 1)


def test_conflict_shows_clear_message(page: Page, console_url: str, seeded: Seeded) -> None:
    def conflict(route: Route, _request: Request) -> None:
        route.fulfill(
            status=409,
            content_type="application/json",
            body='{"detail": "incident is auto-closed"}',
        )

    login(page, console_url)
    page.route(re.compile(r".*/api/v1/incidents/.+/actions$"), conflict)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Acknowledge").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("auto-closed")
    expect(page.get_by_test_id("queue-row")).to_have_count(seeded.open_count)


def test_reopened_incident_returns_to_queue_live(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    iid = ingest.incident(verdict="REVIEW", camera="gate")
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="Acknowledge").click()
    expect(page.get_by_test_id("queue-row")).to_have_count(0)
    ingest.incident(iid, verdict="ALERT", camera="gate")  # verdict raised -> reopened
    expect(page.get_by_test_id("queue-row")).to_have_count(1)
    expect(page.get_by_test_id("queue-row").first).to_contain_text("ALERT")


def test_alert_before_review_and_demo_time_badge(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.incident(verdict="REVIEW", ago_s=10)
    login(page, console_url)
    expect(page.get_by_test_id("demo-time")).to_be_hidden()
    ingest.incident(verdict="ALERT", ago_s=600, demo_time=True)
    rows = page.get_by_test_id("queue-row")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("ALERT")
    expect(rows.nth(1)).to_contain_text("REVIEW")
    expect(page.get_by_test_id("demo-time")).to_be_visible()


def test_detail_shows_rule_reasons_and_clip_pending(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    ingest.incident(
        verdict="ALERT", rule_ids=["CON-01"], reasons=["person in equipment yard after hours"]
    )
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    detail = page.get_by_test_id("detail")
    expect(detail).to_contain_text("CON-01")
    expect(detail).to_contain_text("person in equipment yard after hours")
    expect(detail).to_contain_text("No snapshot yet")
    page.get_by_role("tab", name="Clip").click()
    expect(detail).to_contain_text("Clip pending")


def test_logout_ends_session(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.get_by_role("button", name="Log out").click()
    expect(page).to_have_url(f"{console_url}/login")
    page.goto(f"{console_url}/")
    expect(page).to_have_url(f"{console_url}/login")


def test_all_pages_render_without_csp_violations(
    page: Page, console_url: str, seeded: Seeded
) -> None:
    problems: list[str] = []
    page.on(
        "console",
        lambda m: problems.append(m.text) if m.type in ("error", "warning") else None,
    )
    page.on("pageerror", lambda e: problems.append(str(e)))
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    for path in PAGES:
        response = page.goto(f"{console_url}{path}")
        assert response is not None and response.status == 200
        csp = response.headers["content-security-policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
        expect(page.locator("main")).to_be_visible()
    page.goto(f"{console_url}/next-phase")
    expect(page.get_by_text("Next phase — not live").first).to_be_visible()
    page.goto(f"{console_url}/results")
    expect(page.get_by_text("No scoring report yet")).to_be_visible()
    # Broken demo snapshot bytes produce an image error, which is fine; CSP errors are not.
    assert [p for p in problems if "Content Security Policy" in p or "Uncaught" in p] == []
