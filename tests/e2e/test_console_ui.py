"""Guard console UI, driven in a real browser against a live console fed by the ingest API."""

import base64
import re
from dataclasses import replace
from datetime import timedelta

import pytest
from playwright.sync_api import Locator, Page, Request, Route, expect

from sitewatch.console.settings import site_window
from tests.e2e.support import OPERATOR_PASSWORD, OPERATOR_USER, Ingest, LiveServer, Seeded

pytestmark = pytest.mark.e2e

PAGES = ["/", "/live", "/noise", "/results", "/audit", "/next-phase"]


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
        "113 motion triggers → 2 alerts · 2 reviews"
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


def test_raise_while_false_alarm_form_open_is_refused(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    """R47: the guard opens the false-alarm form on a REVIEW; the site raises it to ALERT
    before they confirm. Nothing is saved, the guard is told, and the ALERT stays queued."""
    iid = ingest.incident(verdict="REVIEW", camera="gate")
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("animal")
    ingest.incident(iid, verdict="ALERT", camera="gate")  # raised while the form is open
    expect(page.get_by_test_id("queue-row").first).to_contain_text("ALERT")
    with page.expect_response(re.compile(r"/api/v1/incidents/.+/actions$")) as info:
        page.get_by_role("button", name="Confirm").click()
    assert info.value.status == 409
    assert info.value.request.post_data_json["seen_verdict"] == "REVIEW"
    assert info.value.request.post_data_json["seen_incident_id"] == iid
    expect(page.get_by_test_id("action-feedback")).to_contain_text(
        "Verdict changed to ALERT — review again"
    )
    expect(page.get_by_test_id("queue-row")).to_have_count(1)
    expect(page.get_by_test_id("detail")).to_contain_text("ALERT")
    # Having seen the ALERT, the guard can still decide.
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("animal")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("queue-row")).to_have_count(0)
    expect(page.get_by_test_id("action-feedback")).to_contain_text("False alarm")


def test_switching_incident_while_detail_loads_cannot_act_on_it(
    page: Page, console_url: str, ingest: Ingest
) -> None:
    """R47 binding: while B's detail is still loading, the screen shows A (an ALERT); no action
    may go to B with A's verdict. Once B has loaded, the action carries B's verdict and id."""
    a = ingest.incident(verdict="ALERT", camera="yard")
    b = ingest.incident(verdict="REVIEW", camera="gate")
    login(page, console_url)
    page.locator(f'.qrow[data-id="{a}"]').click()
    expect(page.get_by_test_id("detail")).to_contain_text(a)
    held: list[Route] = []
    page.route(re.compile(rf".*/api/v1/incidents/{b}$"), lambda route, _req: held.append(route))
    posts: list[Request] = []
    page.on("request", lambda r: posts.append(r) if r.url.endswith("/actions") else None)
    page.locator(f'.qrow[data-id="{b}"]').click()
    expect(page.locator("#actions")).to_be_hidden()
    assert held, "B's detail request should be in flight"
    # Even a click that reaches the (hidden) button cannot act on B with A's verdict.
    page.evaluate("document.getElementById('btn-ack').click()")
    page.evaluate("document.getElementById('btn-false').click()")
    expect(page.locator("#form-false")).to_be_hidden()
    page.wait_for_timeout(300)
    assert posts == []
    held[0].continue_()
    page.unroute(re.compile(rf".*/api/v1/incidents/{b}$"))  # also releases any later holds
    expect(page.get_by_test_id("detail")).to_contain_text(b)
    expect(page.locator("#actions")).to_be_visible()
    with page.expect_response(re.compile(r"/api/v1/incidents/.+/actions$")) as info:
        page.get_by_role("button", name="Acknowledge").click()
    assert info.value.status == 200
    sent = info.value.request.post_data_json
    assert sent["seen_verdict"] == "REVIEW" and sent["seen_incident_id"] == b
    assert info.value.url.endswith(f"/incidents/{b}/actions")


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
    page.get_by_role("button", name="Sign out").click()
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


# --- fix round 1 (R38) -------------------------------------------------------------------


def test_sound_toggle_first_click_enables_not_mutes(page: Page, console_url: str) -> None:
    login(page, console_url)
    toggle = page.locator("#sound-toggle")
    expect(page.locator("#sound-label")).to_have_text("Click to enable sound")
    toggle.click()
    expect(page.locator("#sound-label")).to_have_text("Sound on")
    expect(toggle).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("localStorage.getItem('sitewatch.muted')") != "1"
    page.reload()
    expect(page.get_by_test_id("live-indicator")).to_have_text("LIVE")
    expect(page.locator("#sound-label")).not_to_have_text("Muted")
    # A second click (sound already running) is an explicit mute, and that one persists.
    page.locator("#sound-toggle").click()
    expect(page.locator("#sound-label")).to_have_text("Sound on")
    page.locator("#sound-toggle").click()
    expect(page.locator("#sound-label")).to_have_text("Muted")
    page.reload()
    expect(page.locator("#sound-label")).to_have_text("Muted")
    page.locator("#sound-toggle").click()  # explicit unmute
    expect(page.locator("#sound-label")).to_have_text("Sound on")


def test_any_click_on_the_page_unlocks_sound(page: Page, console_url: str, seeded: Seeded) -> None:
    login(page, console_url)
    expect(page.locator("#sound-label")).to_have_text("Click to enable sound")
    page.get_by_test_id("queue-row").nth(1).click()
    expect(page.locator("#sound-label")).to_have_text("Sound on")


def test_escalated_incidents_stay_visible(page: Page, console_url: str, seeded: Seeded) -> None:
    login(page, console_url)
    expect(page.get_by_test_id("escalated-row")).to_have_count(0)
    first = page.get_by_test_id("queue-row").first
    first.click()
    page.get_by_role("button", name="Escalate").click()
    page.get_by_label("Note").fill("Police called")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("queue-row")).to_have_count(seeded.open_count - 1)
    escalated = page.get_by_test_id("escalated-row")
    expect(escalated).to_have_count(1)
    expect(escalated).to_contain_text("Construction B")
    page.get_by_test_id("queue-row").first.click()
    escalated.click()
    expect(page.get_by_test_id("detail")).to_contain_text("Escalated")
    expect(page.get_by_test_id("detail")).to_contain_text("Construction B")


def test_queue_rows_show_minutes_ago(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.incident(verdict="ALERT", ago_s=125)
    ingest.incident(verdict="REVIEW", ago_s=20)
    login(page, console_url)
    rows = page.get_by_test_id("queue-row")
    expect(rows.nth(0)).to_contain_text("2 min ago")
    expect(rows.nth(1)).to_contain_text("just now")


def test_new_alert_flash_survives_rebuilds(page: Page, console_url: str, ingest: Ingest) -> None:
    login(page, console_url)
    ingest.incident(verdict="ALERT", camera="gate")
    row = page.get_by_test_id("queue-row").filter(has_text="gate")
    expect(row).to_have_class(re.compile(r"\bis-new\b"))
    ingest.incident(verdict="REVIEW", camera="dock")  # forces a queue rebuild
    expect(page.get_by_test_id("queue-row")).to_have_count(2)
    expect(row).to_have_class(re.compile(r"\bis-new\b"))
    assert row.evaluate("el => el.style.animationDelay").startswith("-")
    expect(page.get_by_test_id("queue-row").filter(has_text="dock")).not_to_have_class(
        re.compile(r"\bis-new\b")
    )


def test_conflict_on_dismissed_says_already_dismissed(
    page: Page, console_url: str, seeded: Seeded
) -> None:
    def conflict(route: Route, _request: Request) -> None:
        route.fulfill(status=409, content_type="application/json", body='{"detail": "x"}')

    def as_dismissed(route: Route, _request: Request) -> None:
        response = route.fetch()
        body = response.json()
        body["verdict"] = "DISMISSED"
        route.fulfill(response=response, json=body)

    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    expect(page.get_by_test_id("detail")).to_contain_text("ALERT")
    page.route(re.compile(r".*/api/v1/incidents/[^/]+/actions$"), conflict)
    page.route(re.compile(r".*/api/v1/incidents/[^/?]+$"), as_dismissed)
    page.get_by_role("button", name="Acknowledge").click()
    expect(page.get_by_test_id("action-feedback")).to_contain_text("Already dismissed by the site")


# --- clock skew (R39) ----------------------------------------------------------------------


def test_skewed_alert_still_reaches_queue_with_chip(
    page: Page, console_url: str, ingest: Ingest, server: LiveServer
) -> None:
    login(page, console_url)
    far = server.clock.now() + timedelta(days=400)  # site clock a year ahead
    ingest.incident(verdict="ALERT", camera="skewcam", started_at=far, updated_at=far)
    row = page.get_by_test_id("queue-row").filter(has_text="skewcam")
    expect(row).to_contain_text("ALERT")
    expect(row.get_by_test_id("clock-skew")).to_have_text("Clock skew — times approximate")
    row.click()
    expect(page.get_by_test_id("detail").get_by_test_id("clock-skew")).to_be_visible()
    page.goto(f"{console_url}/audit?action=clock+skew+corrected")
    expect(page.get_by_test_id("audit-row")).to_have_count(1)


def test_site_clock_skew_badge_on_and_off(page: Page, console_url: str, ingest: Ingest) -> None:
    ingest.heartbeat("retail-c", {"entrance": "online"}, skew_s=-900)
    login(page, console_url)
    retail = page.get_by_test_id("site-row").filter(has_text="Retail C")
    expect(retail.get_by_test_id("site-clock-skew")).to_contain_text("site clock 15 min behind")
    expect(retail).to_contain_text("Online")
    ingest.heartbeat("retail-c", {"entrance": "online"}, skew_s=10)
    expect(retail.get_by_test_id("site-clock-skew")).to_have_count(0)


# --- next-phase mockup: shell, login, users, sites -----------------------------------------

TABS = ["Login", "Users", "Sites", "Zones", "Rules", "Alert routing"]


def open_mockup(page: Page, console_url: str) -> None:
    login(page, console_url)
    page.goto(f"{console_url}/next-phase")
    expect(page.get_by_text("Next phase — not live").first).to_be_visible()


def tab(page: Page, name: str) -> Locator:
    return page.locator("#mock-tabs").get_by_role("tab", name=re.compile(f"^{name}"))


def test_mockup_tabs_and_roles(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    for name in TABS:
        tab(page, name).click()
        expect(tab(page, name)).to_have_attribute("aria-selected", "true")
    tab(page, "Users").click()
    page.get_by_label("Viewing as").select_option("Supervisor")
    expect(tab(page, "Sites")).to_have_attribute("aria-selected", "true")
    users = tab(page, "Users")
    expect(users).to_have_attribute("aria-disabled", "true")
    expect(users).to_contain_text("Admins only")
    expect(tab(page, "Zones")).to_contain_text("Admins only")
    users.click(force=True)
    users.focus()
    page.keyboard.press("Enter")
    expect(tab(page, "Sites")).to_have_attribute("aria-selected", "true")
    expect(tab(page, "Rules")).not_to_have_attribute("aria-disabled", "true")
    expect(tab(page, "Alert routing")).not_to_have_attribute("aria-disabled", "true")
    page.get_by_label("Viewing as").select_option("Guard")
    expect(tab(page, "Login")).to_have_attribute("aria-selected", "true")
    for name in TABS[1:]:
        expect(tab(page, name)).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#mock-access-note")).to_have_text("Guards use the live console only")
    tab(page, "Sites").click(force=True)
    expect(tab(page, "Login")).to_have_attribute("aria-selected", "true")
    # The page never scrolls sideways at 1920 px.
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_mockup_login_screen(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    posts: list[str] = []
    page.on("request", lambda r: posts.append(r.url) if r.method != "GET" else None)
    panel = page.locator("#panel-login")
    expect(panel.get_by_label("User")).to_be_visible()
    expect(panel.get_by_label("Password")).to_be_visible()
    expect(panel.get_by_label("2-step code (optional)")).to_be_visible()
    expect(panel.get_by_role("button", name="Forgot password")).to_be_visible()
    expect(panel.get_by_text("Any username and password works in this preview.")).to_be_visible()
    panel.get_by_label("User").fill("anyone")
    panel.get_by_role("button", name="Sign in").click()
    expect(panel.get_by_text("Signed in as Admin")).to_be_visible()
    assert posts == []


def test_mockup_users_add(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Users").click()
    panel = page.locator("#panel-users")
    for name in ("Alex Admin", "Sam Supervisor", "Gita Guard"):
        expect(panel.get_by_text(name, exact=True)).to_be_visible()
    rows = panel.locator("tbody tr")
    expect(rows).to_have_count(3)
    expect(panel.get_by_text("In this preview the password is not stored or sent.")).to_be_visible()
    panel.get_by_label("Name", exact=True).fill("Dana Dispatcher")
    panel.get_by_label("Email").fill("dana@example.com")
    panel.get_by_label("Role").select_option("Supervisor")
    panel.get_by_label("Warehouse A").check()
    panel.get_by_label("Temporary password").fill("temp-pass-1")
    panel.get_by_role("button", name="Add user").click()
    expect(rows).to_have_count(4)
    expect(rows.last).to_contain_text("Dana Dispatcher")
    expect(rows.last).to_contain_text("dana@example.com")
    rows.first.get_by_role("button", name="Reset password").click()
    expect(rows.first).to_contain_text("Temporary password sent")
    page.reload()
    tab(page, "Users").click()
    expect(page.locator("#panel-users tbody tr")).to_have_count(3)


def test_mockup_sites_real_data(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    panel = page.locator("#panel-sites")
    expect(panel.locator("[data-testid=mock-site]")).to_have_count(4)
    for name, tz, cam in (
        ("Warehouse A", "America/Chicago", "wh_dock"),
        ("Construction B", "America/Denver", "con_yard"),
        ("Retail C", "America/New_York", "ret_entrance"),
        ("Care D", "America/Los_Angeles", "care_exit"),
    ):
        card = panel.locator("[data-testid=mock-site]", has_text=name)
        expect(card).to_contain_text(tz)
        expect(card).to_contain_text("6:00 PM – 6:00 AM")
        expect(card).to_contain_text(cam)


def test_mockup_keyboard_tabs(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    page.get_by_label("Viewing as").select_option("Supervisor")
    tab(page, "Sites").focus()
    page.keyboard.press("ArrowLeft")
    # Users is greyed for a supervisor, so the arrow skips it and lands on Login.
    expect(tab(page, "Login")).to_have_attribute("aria-selected", "true")
    expect(tab(page, "Login")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(tab(page, "Sites")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowRight")
    expect(tab(page, "Rules")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowLeft")
    expect(tab(page, "Sites")).to_have_attribute("aria-selected", "true")


def test_mockup_seed_error_shows_note_not_breakage(page: Page, console_url: str) -> None:
    def fail(route: Route) -> None:
        route.fulfill(json={"sites": [], "error": "Site configuration not available"}, status=200)

    page.route("**/api/v1/mockup/setup", fail)
    open_mockup(page, console_url)
    for name in ("Sites", "Users"):
        tab(page, name).click()
        expect(
            page.get_by_role("note").filter(has_text="Site configuration not available")
        ).to_be_visible()
    expect(page.locator("#panel-users tbody tr")).to_have_count(3)


def _no_sideways_scroll(page: Page) -> bool:
    return bool(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))


def test_mockup_long_content_scrolls_inside_cards(page: Page, console_url: str) -> None:
    long_site = "Very long site name " * 10 + "X" * 200
    long_cam = "cam_" + "y" * 200
    seed = {
        "error": None,
        "sites": [
            {
                "site_id": "long-1",
                "name": long_site,
                "site_type": "warehouse",
                "timezone": "America/Chicago",
                "schedule": [{"days": [], "start": "18:00", "end": "06:00"}],
                "cameras": [
                    {
                        "name": f"{long_cam}{i}",
                        "zones": ["z" * 120, "door"],
                        "snapshot_incident_id": None,
                    }
                    for i in range(25)
                ],
                "rules": [],
            }
        ],
    }
    page.route("**/api/v1/mockup/setup", lambda route: route.fulfill(json=seed))
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    expect(page.locator("[data-testid=mock-site]")).to_have_count(1)
    assert _no_sideways_scroll(page)
    assert page.evaluate(
        "(() => { const t = document.querySelector('#panel-sites .table-scroll');"
        " return t.scrollWidth > t.clientWidth; })()"
    )
    tab(page, "Users").click()
    panel = page.locator("#panel-users")
    panel.get_by_label("Name", exact=True).fill("N" * 220)
    panel.get_by_label("Email").fill("e" * 200 + "@example.com")
    panel.get_by_role("button", name="Add user").click()
    expect(panel.locator("tbody tr")).to_have_count(4)
    assert _no_sideways_scroll(page)
    assert page.evaluate(
        "(() => { const t = document.querySelector('#panel-users .table-scroll');"
        " return t.scrollWidth > t.clientWidth; })()"
    )


def test_mockup_focus_and_state_survive_rerenders(page: Page, console_url: str) -> None:
    held: list[Route] = []
    page.route("**/api/v1/mockup/setup", lambda route: held.append(route))
    open_mockup(page, console_url)
    login_panel = page.locator("#panel-login")
    login_panel.get_by_label("User").fill("half-typed")
    login_panel.get_by_role("button", name="Sign in").click()
    expect(login_panel.get_by_text("Signed in as Admin")).to_be_visible()
    tab(page, "Users").click()
    users = page.locator("#panel-users")
    users.locator("tbody tr").first.get_by_role("button", name="Reset password").click()
    users.get_by_label("Name", exact=True).fill("Half Typed")
    page.get_by_label("Viewing as").select_option("Supervisor")
    page.get_by_label("Viewing as").select_option("Admin")
    tab(page, "Users").click()
    # The seed arrives only now; nothing the user did may be wiped.
    assert len(held) == 1
    held[0].continue_()
    expect(users.get_by_label("Warehouse A")).to_be_visible()
    expect(users.locator("tbody tr").first).to_contain_text("Temporary password sent")
    expect(users.get_by_label("Name", exact=True)).to_have_value("Half Typed")
    tab(page, "Login").click()
    expect(login_panel.get_by_text("Signed in as Admin")).to_be_visible()
    expect(login_panel.get_by_label("User")).to_have_value("half-typed")
    tab(page, "Users").click()
    users.get_by_label("Email").fill("half@example.com")
    users.get_by_role("button", name="Add user").click()
    expect(users.locator("tbody tr")).to_have_count(4)
    expect(users.get_by_label("Name", exact=True)).to_be_focused()
    expect(users.get_by_label("Name", exact=True)).to_have_value("")


# --- next-phase mockup: zones, rules, alert routing ------------------------------------------

FIXED_SENTENCE = (
    "Anything that might be a person is never silently dropped: "
    "if a rule cannot decide, it goes to REVIEW."
)


TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////"
    "////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAA"
    "AAAAAAAAAP/aAAgBAQABPxA="
)


def pick_zone_camera(page: Page, site: str = "Construction B", camera: str = "con_yard") -> Locator:
    tab(page, "Zones").click()
    panel = page.locator("#panel-zones")
    panel.get_by_label("Site", exact=True).select_option(label=site)
    panel.get_by_label("Camera", exact=True).select_option(label=camera)
    return panel


def click_frame(page: Page, panel: Locator, fractions: list[tuple[float, float]]) -> None:
    box = panel.locator(".zone-overlay").bounding_box()
    assert box is not None
    for fx, fy in fractions:
        page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)


def test_mockup_zone_drawing(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    panel = pick_zone_camera(page)
    expect(panel.get_by_test_id("zone-frame")).to_contain_text("No snapshot yet — placeholder")
    square = [(0.2, 0.2), (0.6, 0.2), (0.6, 0.7), (0.2, 0.7)]
    click_frame(page, panel, square)
    expect(panel.locator(".zone-dot")).to_have_count(4)
    panel.get_by_role("button", name="Undo point").click()
    expect(panel.locator(".zone-dot")).to_have_count(3)
    click_frame(page, panel, [(0.2, 0.7)])
    panel.get_by_label("Zone name").fill("fence")
    panel.get_by_role("button", name="Save zone").click()
    expect(panel.get_by_test_id("zone-list").locator("li").last).to_contain_text("fence (4 points)")
    polygon = panel.locator("svg polygon")
    expect(polygon).to_have_count(1)
    points = (polygon.get_attribute("points") or "").split()
    assert len(points) == 4
    first_x = float(points[0].split(",")[0]) / 1600
    assert abs(first_x - 0.2) < 0.01


def test_mockup_zone_snapshot(page: Page, console_url: str, ingest: Ingest) -> None:
    iid = ingest.incident(site="construction-b", camera="con_yard", verdict="ALERT", ago_s=60)
    ingest.media(iid, "snapshot", TINY_JPEG)
    open_mockup(page, console_url)
    panel = pick_zone_camera(page)
    img = panel.get_by_test_id("zone-frame").locator("img")
    expect(img).to_have_attribute("src", re.compile(r"/snapshot$"))
    expect(panel.get_by_text("No snapshot yet — placeholder")).to_have_count(0)


def test_mockup_rules_real(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Rules").click()
    panel = page.locator("#panel-rules")
    expect(panel.get_by_text(FIXED_SENTENCE)).to_be_visible()
    panel.get_by_label("Site", exact=True).select_option(label="Construction B")
    rows = panel.get_by_test_id("rules-table").locator("tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("CON-01")
    expect(rows.nth(0)).to_contain_text("person")
    expect(rows.nth(0)).to_contain_text("perimeter, equipment_yard")
    expect(rows.nth(0)).to_contain_text("5 s")
    expect(rows.nth(0)).to_contain_text("ALERT")
    expect(rows.nth(1)).to_contain_text("CON-02")
    form = panel.locator("#mock-rule-add")
    form.get_by_label("Who").select_option(label="Vehicle")
    form.get_by_label("Where").select_option("equipment_yard")
    form.get_by_label("How long (seconds)").fill("9")
    form.get_by_label("When").fill("8:00 PM – 5:00 AM")
    form.get_by_label("Result").select_option("REVIEW")
    assert form.get_by_label("Sensitivity").get_attribute("type") == "range"
    form.get_by_role("button", name="Add rule").click()
    expect(rows).to_have_count(3)
    expect(rows.nth(2)).to_contain_text("New")
    expect(rows.nth(2)).to_contain_text("9 s")
    expect(rows.nth(2)).to_contain_text("REVIEW")
    page.locator("#mock-role").select_option("Supervisor")
    expect(form).to_be_hidden()
    expect(panel.get_by_label("Hours for CON-01")).to_be_editable()
    expect(panel.get_by_label("Sensitivity for CON-01")).to_be_enabled()
    page.locator("#mock-role").select_option("Admin")
    expect(form).to_be_visible()


def test_mockup_rules_scroll_inside_card(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Rules").click()
    panel = page.locator("#panel-rules")
    panel.get_by_label("Site", exact=True).select_option(label="Care D")
    expect(panel.get_by_test_id("rules-table").locator("tbody tr").first).to_be_visible()
    assert _no_sideways_scroll(page)


def test_mockup_routing_defaults(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Alert routing").click()
    panel = page.locator("#panel-alert-routing")
    routes = panel.get_by_test_id("mock-route")
    expect(routes).to_have_count(2)
    expect(routes.nth(0)).to_contain_text("ALERT")
    expect(routes.nth(0)).to_contain_text("Console, Phone push, Sound")
    expect(routes.nth(0)).to_contain_text("5 min")
    expect(routes.nth(1)).to_contain_text("REVIEW")
    expect(routes.nth(1)).to_contain_text("Console")
    page.locator("#mock-role").select_option("Supervisor")
    expect(routes).to_have_count(2)
    expect(panel.get_by_role("button", name=re.compile(r"^(Add|Edit|Delete)"))).to_have_count(0)


# --- next-phase mockup: create, edit, delete (users, sites) ------------------------------------


def user_row(page: Page, name: str) -> Locator:
    return page.locator("#panel-users tbody tr").filter(has_text=name)


def test_mockup_users_edit_delete(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Users").click()
    panel = page.locator("#panel-users")
    sam = user_row(page, "Sam Supervisor")
    sam.get_by_role("button", name="Edit").click()
    panel.get_by_label("Email for Sam Supervisor").fill("sam.s@example.com")
    panel.get_by_role("button", name="Save").click()
    expect(user_row(page, "Sam Supervisor")).to_contain_text("sam.s@example.com")
    gita = user_row(page, "Gita Guard")
    gita.get_by_role("button", name="Delete").click()
    expect(gita.get_by_text("Delete?")).to_be_visible()
    gita.get_by_role("button", name="Cancel").click()
    expect(panel.locator("tbody tr")).to_have_count(3)
    gita.get_by_role("button", name="Delete").click()
    gita.get_by_role("button", name="Yes").click()
    expect(panel.locator("tbody tr")).to_have_count(2)
    expect(panel.get_by_text("Gita Guard", exact=True)).to_have_count(0)
    page.reload()
    tab(page, "Users").click()
    expect(page.locator("#panel-users tbody tr")).to_have_count(3)


def test_mockup_sites_crud(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    panel = page.locator("#panel-sites")
    add = panel.locator("#mock-site-add")
    add.get_by_label("Site name").fill("Depot E")
    add.get_by_label("Type").select_option("warehouse")
    add.get_by_label("Time zone").fill("Europe/London")
    add.get_by_label("Hours start").fill("19:00")
    add.get_by_label("Hours end").fill("07:00")
    add.get_by_label("Add camera", exact=True).fill("depot_gate")
    add.get_by_role("button", name="Add camera").click()
    add.get_by_role("button", name="Add site").click()
    cards = panel.get_by_test_id("mock-site")
    expect(cards).to_have_count(5)
    depot = cards.filter(has_text="Depot E")
    expect(depot).to_contain_text("Europe/London")
    expect(depot).to_contain_text("7:00 PM – 7:00 AM")
    expect(depot).to_contain_text("depot_gate")
    depot.get_by_role("button", name="Edit").click()
    depot.get_by_label("Site name").fill("Depot East")
    depot.get_by_role("button", name="Save").click()
    expect(cards.filter(has_text="Depot East")).to_have_count(1)
    expect(cards.filter(has_text="Depot E", has_not_text="Depot East")).to_have_count(0)
    retail = cards.filter(has_text="Retail C")
    retail.get_by_role("button", name="Delete").click()
    expect(retail).to_contain_text("zones")
    expect(retail).to_contain_text("rules")
    expect(retail).to_contain_text("routes")
    retail.get_by_role("button", name="Yes").click()
    expect(cards.filter(has_text="Retail C")).to_have_count(0)
    tab(page, "Rules").click()
    sites = page.locator("#panel-rules").get_by_label("Site", exact=True).locator("option")
    expect(sites).to_have_text(["Care D", "Construction B", "Warehouse A", "Depot East"])


def test_mockup_site_package_and_window(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    panel = page.locator("#panel-sites")
    add = panel.locator("#mock-site-add")
    package = add.get_by_label("Package")
    window = add.get_by_label("Console window")
    expect(package.locator("option")).to_have_text(["Not set", "Alert", "Pro", "Guarded"])
    expect(window.locator("option")).to_have_text(["12 hours", "24 hours"])
    package.select_option("alert")
    expect(window).to_have_value("12")
    package.select_option("pro")
    expect(window).to_have_value("24")
    package.select_option("alert")
    window.select_option("24")
    expect(window).to_have_value("24")
    add.get_by_label("Site name").fill("Depot E")
    add.get_by_label("Add camera", exact=True).fill("depot_gate")
    add.get_by_role("button", name="Add camera").click()
    add.get_by_role("button", name="Add site").click()
    depot = panel.get_by_test_id("mock-site").filter(has_text="Depot E")
    expect(depot).to_contain_text("Alert")
    expect(depot).to_contain_text("24 hours")
    depot.get_by_role("button", name="Edit").click()
    depot.get_by_label("Console window").select_option("12")  # start from 12, so Guarded shows
    expect(depot.get_by_label("Console window")).to_have_value("12")
    depot.get_by_label("Package").select_option("guarded")
    expect(depot.get_by_label("Console window")).to_have_value("24")
    depot.get_by_label("Package").select_option("alert")
    expect(depot.get_by_label("Console window")).to_have_value("12")
    depot.get_by_role("button", name="Save").click()
    expect(depot).to_contain_text("12 hours")
    expect(page.locator(".mockup-banner")).to_be_visible()
    page.reload()
    tab(page, "Sites").click()
    expect(panel.get_by_test_id("mock-site")).to_have_count(4)
    expect(panel.get_by_text("Depot E")).to_have_count(0)
    expect(page.locator(".mockup-banner")).to_be_visible()


def test_mockup_crud_hidden_for_supervisor(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    page.get_by_label("Viewing as").select_option("Supervisor")
    crud = re.compile(r"^(Add|Edit|Delete)")
    for name in ("Sites", "Rules", "Alert routing"):
        tab(page, name).click()
        expect(page.get_by_role("button", name=crud)).to_have_count(0)
    tab(page, "Rules").click()
    rules = page.locator("#panel-rules")
    rules.get_by_label("Site", exact=True).select_option(label="Construction B")
    expect(rules.get_by_label("Hours for CON-01")).to_be_editable()
    page.get_by_label("Viewing as").select_option("Admin")
    tab(page, "Sites").click()
    expect(page.locator("#panel-sites").get_by_role("button", name=crud).first).to_be_visible()


def test_mockup_delete_keyboard(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Users").click()
    gita = user_row(page, "Gita Guard")
    gita.get_by_role("button", name="Edit").focus()
    page.keyboard.press("Tab")
    delete = gita.get_by_role("button", name="Delete")
    expect(delete).to_be_focused()
    page.keyboard.press("Enter")
    expect(gita.get_by_role("button", name="Cancel")).to_be_focused()
    page.keyboard.press("Escape")
    expect(gita.get_by_text("Delete?")).to_have_count(0)
    expect(delete).to_be_focused()
    expect(page.locator("#panel-users tbody tr")).to_have_count(3)


def test_mockup_site_edit_keeps_schedule_days(page: Page, console_url: str) -> None:
    seed = {
        "sites": [
            {
                "site_id": "weekday-d",
                "name": "Weekday D",
                "site_type": "retail",
                "timezone": "Europe/London",
                "schedule": [
                    {"start": "18:00", "end": "06:00", "days": ["mon", "tue", "wed", "thu", "fri"]}
                ],
                "cameras": [],
                "rules": [],
            }
        ],
    }
    page.route("**/api/v1/mockup/setup", lambda route: route.fulfill(json=seed))
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    card = page.locator("[data-testid=mock-site]")
    expect(card).to_contain_text("6:00 PM – 6:00 AM (Mon, Tue, Wed, Thu, Fri)")
    card.get_by_role("button", name="Edit").click()
    card.get_by_label("Site name").fill("Weekday E")
    card.get_by_label("Hours end").fill("07:00")
    card.get_by_role("button", name="Save").click()
    expect(card).to_contain_text("Weekday E")
    expect(card).to_contain_text("6:00 PM – 7:00 AM (Mon, Tue, Wed, Thu, Fri)")


def test_mockup_site_half_filled_hours_rejected(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    panel = page.locator("#panel-sites")
    cards = panel.get_by_test_id("mock-site")
    add = panel.locator("#mock-site-add")
    add.get_by_label("Site name").fill("Half F")
    add.get_by_label("Hours start").fill("19:00")
    add.get_by_role("button", name="Add site").click()
    expect(add.get_by_role("alert")).to_contain_text("both hours")
    expect(cards).to_have_count(4)
    card = cards.filter(has_text="Care D")
    before = card.inner_text()
    card.get_by_role("button", name="Edit").click()
    card.get_by_label("Hours end").fill("")
    card.get_by_role("button", name="Save").click()
    expect(card.get_by_role("alert")).to_contain_text("both hours")
    card.get_by_role("button", name="Cancel").click()
    expect(card.get_by_role("heading", name="Care D")).to_be_visible()
    assert card.inner_text() == before


def test_mockup_open_editors_hidden_when_role_drops(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    cards = page.locator("#panel-sites").get_by_test_id("mock-site")
    cards.filter(has_text="Care D").get_by_role("button", name="Edit").click()
    cards.filter(has_text="Retail C").get_by_role("button", name="Delete").click()
    page.get_by_label("Viewing as").select_option("Supervisor")
    expect(page.get_by_role("button", name=re.compile(r"^(Save|Yes)$"))).to_have_count(0)
    expect(page.get_by_text("Delete?")).to_be_hidden()
    page.get_by_label("Viewing as").select_option("Admin")
    expect(page.get_by_role("button", name="Save")).to_be_visible()
    # Users tab: an open row editor and a delete confirm are hidden too.
    tab(page, "Users").click()
    row = page.locator("#panel-users tbody tr").filter(has_text="Sam Supervisor")
    row.get_by_role("button", name="Edit").click()
    page.locator("#panel-users tbody tr").filter(has_text="Gita Guard").get_by_role(
        "button", name="Delete"
    ).click()
    page.get_by_label("Viewing as").select_option("Supervisor")
    page.get_by_label("Viewing as").select_option("Admin")
    tab(page, "Users").click()
    expect(page.locator("#panel-users").get_by_role("button", name="Yes")).to_be_visible()
    page.get_by_label("Viewing as").select_option("Supervisor")
    expect(page.get_by_role("button", name=re.compile(r"^(Save|Yes)$"))).to_have_count(0)


# --- next-phase mockup: create, edit, delete (zones, rules, alert routing) ---------------------


def test_mockup_zones_rename_delete(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    panel = pick_zone_camera(page)
    click_frame(page, panel, [(0.2, 0.2), (0.6, 0.2), (0.6, 0.7), (0.2, 0.7)])
    panel.get_by_label("Zone name").fill("fence")
    panel.get_by_role("button", name="Save zone").click()
    # A rule that uses the new zone.
    tab(page, "Rules").click()
    rules = page.locator("#panel-rules")
    rules.get_by_label("Site", exact=True).select_option(label="Construction B")
    form = rules.locator("#mock-rule-add")
    form.get_by_label("Where").select_option("fence")
    form.get_by_role("button", name="Add rule").click()
    expect(rules.get_by_test_id("rules-table").locator("tbody tr").last).to_contain_text("fence")
    panel = pick_zone_camera(page)
    zones = panel.get_by_test_id("zone-list")
    zones.locator("li").filter(has_text="fence").get_by_role("button", name="Rename").click()
    panel.get_by_label("New name for fence").fill("fence_north")
    zones.locator("li").get_by_role("button", name="Save").click()
    expect(zones).to_contain_text("fence_north (4 points)")
    tab(page, "Rules").click()
    rules = page.locator("#panel-rules")
    rules.get_by_label("Site", exact=True).select_option(label="Construction B")
    expect(rules.get_by_test_id("rules-table").locator("tbody tr").last).to_contain_text(
        "fence_north"
    )
    # Deleting a zone that a real rule uses names that rule in the warning.
    panel = pick_zone_camera(page)
    zones = panel.get_by_test_id("zone-list")
    item = zones.locator("li").filter(has_text="perimeter")
    item.get_by_role("button", name="Delete").click()
    expect(item).to_contain_text("CON-01")
    item.get_by_role("button", name="Yes").click()
    expect(zones).not_to_contain_text("perimeter")
    expect(zones).to_contain_text("equipment_yard")


def test_mockup_rules_edit_delete(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Rules").click()
    panel = page.locator("#panel-rules")
    panel.get_by_label("Site", exact=True).select_option(label="Construction B")
    rows = panel.get_by_test_id("rules-table").locator("tbody tr")
    rows.filter(has_text="CON-01").get_by_role("button", name="Edit").click()
    panel.get_by_label("How long (seconds) for CON-01").fill("10")
    panel.get_by_role("button", name="Save").click()
    row = rows.filter(has_text="CON-01")
    expect(row).to_contain_text("10 s")
    expect(row).to_contain_text("Edited")
    row.get_by_role("button", name="Delete").click()
    expect(row.get_by_text("Delete?")).to_be_visible()
    row.get_by_role("button", name="Yes").click()
    expect(rows.filter(has_text="CON-01")).to_have_count(0)
    expect(rows).to_have_count(1)
    page.reload()
    tab(page, "Rules").click()
    panel = page.locator("#panel-rules")
    panel.get_by_label("Site", exact=True).select_option(label="Construction B")
    row = panel.get_by_test_id("rules-table").locator("tbody tr").filter(has_text="CON-01")
    expect(row).to_contain_text("5 s")
    expect(row).not_to_contain_text("Edited")


def test_mockup_routing_crud(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Alert routing").click()
    panel = page.locator("#panel-alert-routing")
    routes = panel.get_by_test_id("mock-route")
    expect(routes).to_have_count(2)
    add = panel.locator("#mock-route-add")
    add.get_by_label("Result").select_option("REVIEW")
    add.get_by_role("group", name="Sites").get_by_label("Care D").check()
    add.get_by_role("group", name="People").get_by_label("Sam Supervisor").check()
    add.get_by_role("group", name="Channels").get_by_label("Phone push").check()
    add.get_by_role("button", name="Add route").click()
    expect(routes).to_have_count(3)
    new = routes.nth(2)
    expect(new).to_contain_text("REVIEW")
    expect(new).to_contain_text("Care D")
    expect(new).to_contain_text("Sam Supervisor")
    expect(new).to_contain_text("Phone push")
    new.get_by_role("button", name="Edit").click()
    panel.get_by_label("Escalation (minutes)").fill("10")
    panel.get_by_role("button", name="Save").click()
    expect(routes.nth(2)).to_contain_text("10 min")
    # Deleting a user removes them from every route.
    tab(page, "Users").click()
    user_row(page, "Sam Supervisor").get_by_role("button", name="Delete").click()
    user_row(page, "Sam Supervisor").get_by_role("button", name="Yes").click()
    tab(page, "Alert routing").click()
    expect(routes).to_have_count(3)
    expect(panel.get_by_text("Sam Supervisor")).to_have_count(0)
    routes.nth(2).get_by_role("button", name="Delete").click()
    routes.nth(2).get_by_role("button", name="Yes").click()
    expect(routes).to_have_count(2)


def test_mockup_routing_guards_last_route_and_all_sites(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Alert routing").click()
    panel = page.locator("#panel-alert-routing")
    routes = panel.get_by_test_id("mock-route")
    # Deleting the only ALERT route warns first.
    first = routes.nth(0)
    first.get_by_role("button", name="Delete").click()
    expect(first).to_contain_text("No other route sends ALERTs. ALERTs would reach nobody.")
    first.get_by_role("button", name="Cancel").click()
    expect(routes).to_have_count(2)
    # Editing it away from ALERT, or clearing its people, is refused.
    first.get_by_role("button", name="Edit").click()
    panel.get_by_label("Result for route 1").select_option("REVIEW")
    panel.get_by_role("button", name="Save").click()
    expect(panel.get_by_text("No other route sends ALERTs", exact=False).first).to_be_visible()
    panel.get_by_label("Result for route 1").select_option("ALERT")
    panel.get_by_role("group", name="People for route 1").get_by_label("Gita Guard").uncheck()
    panel.get_by_role("button", name="Save").click()
    expect(panel.get_by_text("Pick at least one person to message.")).to_be_visible()
    panel.get_by_role("button", name="Cancel").click()
    expect(routes.nth(0)).to_contain_text("Gita Guard")
    # "All sites" and specific sites exclude each other.
    sites = panel.locator("#mock-route-add").get_by_role("group", name="Sites")
    sites.get_by_label("Care D").check()
    sites.get_by_label("All sites").check()
    expect(sites.get_by_label("Care D")).not_to_be_checked()
    sites.get_by_label("Care D").check()
    expect(sites.get_by_label("All sites")).not_to_be_checked()


def test_mockup_rules_edit_kind_and_priority(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Rules").click()
    panel = page.locator("#panel-rules")
    panel.get_by_label("Site", exact=True).select_option(label="Construction B")
    rows = panel.get_by_test_id("rules-table").locator("tbody tr")
    rows.filter(has_text="CON-01").get_by_role("button", name="Edit").click()
    panel.get_by_label("Kind for CON-01").select_option("allow")
    panel.get_by_label("Priority for CON-01").select_option("low")
    panel.get_by_role("button", name="Save").click()
    expect(rows.filter(has_text="CON-01")).to_contain_text("kind allow, priority low")


# --- next-phase mockup: camera list for large sites ---------------------------------------------


def con_b_card(page: Page) -> Locator:
    tab(page, "Sites").click()
    return (
        page.locator("#panel-sites").get_by_test_id("mock-site").filter(has_text="Construction B")
    )


def test_mockup_camera_list_add_rename_remove(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    card = con_b_card(page)
    card.get_by_role("button", name="Edit").click()
    expect(card.get_by_label("Cameras (comma separated)")).to_have_count(0)
    expect(card.get_by_label("Camera name con_yard")).to_have_value("con_yard")
    card.get_by_label("Add camera", exact=True).fill("gate_2")
    card.get_by_role("button", name="Add camera").click()
    expect(card.get_by_label("Camera name gate_2")).to_have_value("gate_2")
    card.get_by_label("Camera name con_yard").fill("yard_north")
    card.get_by_role("button", name="Save").click()
    expect(card).to_contain_text("yard_north")
    expect(card).to_contain_text("gate_2")
    tab(page, "Zones").click()
    zones = page.locator("#panel-zones")
    zones.get_by_label("Site", exact=True).select_option(label="Construction B")
    expect(zones.get_by_label("Camera", exact=True).locator("option")).to_have_text(
        ["yard_north", "gate_2"]
    )
    tab(page, "Rules").click()
    rules = page.locator("#panel-rules")
    rules.get_by_label("Site", exact=True).select_option(label="Construction B")
    expect(rules).not_to_contain_text("con_yard")
    card = con_b_card(page)
    card.get_by_role("button", name="Edit").click()
    card.get_by_role("button", name="Remove camera gate_2").click()
    expect(card.get_by_text("Delete?")).to_be_visible()
    card.get_by_role("button", name="Yes").click()
    expect(card.get_by_label("Camera name gate_2")).to_have_count(0)
    card.get_by_role("button", name="Save").click()
    expect(card).not_to_contain_text("gate_2")
    expect(card).to_contain_text("yard_north")


def test_mockup_camera_remove_warns(page: Page, console_url: str) -> None:
    seed = {
        "error": None,
        "sites": [
            {
                "site_id": "dock-1",
                "name": "Dock One",
                "site_type": "warehouse",
                "timezone": "UTC",
                "schedule": [],
                "cameras": [
                    {"name": "dock_a", "zones": ["door", "ramp"], "snapshot_incident_id": None},
                    {"name": "dock_b", "zones": [], "snapshot_incident_id": None},
                ],
                "rules": [
                    {
                        "rule_id": "DOCK-01",
                        "kind": "intrusion",
                        "cameras": ["dock_a"],
                        "zones": [],
                        "priority": "high",
                        "schedule": [],
                        "sensitivity": 3,
                    }
                ],
            }
        ],
    }
    page.route("**/api/v1/mockup/setup", lambda route: route.fulfill(json=seed))
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    card = page.locator("[data-testid=mock-site]")
    card.get_by_role("button", name="Edit").click()
    card.get_by_role("button", name="Remove camera dock_a").click()
    box = card.locator(".mock-confirm")
    expect(box).to_contain_text("2 zones")
    expect(box).to_contain_text("DOCK-01")
    box.get_by_role("button", name="Cancel").click()
    expect(card.get_by_label("Camera name dock_a")).to_have_count(1)
    card.get_by_role("button", name="Remove camera dock_b").click()
    expect(card.locator(".mock-confirm")).to_contain_text("0 zones")
    expect(card.locator(".mock-confirm")).not_to_contain_text("DOCK-01")


def test_mockup_camera_validation(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    card = con_b_card(page)
    card.get_by_role("button", name="Edit").click()
    card.get_by_role("button", name="Add camera").click()
    expect(card.get_by_role("alert").filter(has_text="name")).to_be_visible()
    expect(card.get_by_label(re.compile("^Camera name"))).to_have_count(1)
    card.get_by_label("Add camera", exact=True).fill("con_yard")
    card.get_by_role("button", name="Add camera").click()
    expect(card.get_by_role("alert").filter(has_text="already")).to_be_visible()
    expect(card.get_by_label(re.compile("^Camera name"))).to_have_count(1)
    card.get_by_label("Camera name con_yard").fill("")
    card.get_by_role("button", name="Save").click()
    expect(card.get_by_role("alert").filter(has_text="name")).to_be_visible()
    expect(card.get_by_role("button", name="Save")).to_be_visible()


def test_mockup_camera_search_many(page: Page, console_url: str) -> None:
    cams = [
        {"name": f"{kind}_{i:02d}", "zones": [], "snapshot_incident_id": None}
        for kind in ("dock", "yard", "aisle")
        for i in range(1, 9)
    ] + [{"name": "dock_roof", "zones": [], "snapshot_incident_id": None}]
    assert len(cams) == 25
    seed = {
        "error": None,
        "sites": [
            {
                "site_id": "big-1",
                "name": "Big Site",
                "site_type": "warehouse",
                "timezone": "UTC",
                "schedule": [],
                "cameras": cams,
                "rules": [],
            }
        ],
    }
    page.route("**/api/v1/mockup/setup", lambda route: route.fulfill(json=seed))
    page.set_viewport_size({"width": 1920, "height": 1080})
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    card = page.locator("[data-testid=mock-site]")
    rows = card.locator("tbody tr:visible")
    expect(rows).to_have_count(25)
    card.get_by_label("Search cameras").fill("dock")
    expect(rows).to_have_count(9)
    assert _no_sideways_scroll(page)
    card.get_by_role("button", name="Edit").click()
    items = card.get_by_label(re.compile("^Camera name")).filter(visible=True)
    expect(items).to_have_count(25)
    card.get_by_label("Search cameras").fill("dock")
    expect(items).to_have_count(9)
    card.get_by_label("Search cameras").fill("zzz")
    expect(items).to_have_count(0)
    assert _no_sideways_scroll(page)
    card.get_by_label("Search cameras").fill("")
    expect(items).to_have_count(25)
    card.get_by_role("button", name="Cancel").click()
    expect(card.locator("tbody tr:visible")).to_have_count(25)


# --- next-phase mockup: find cameras -----------------------------------------------------------


def wh_card(page: Page) -> Locator:
    tab(page, "Sites").click()
    return page.locator("#panel-sites").get_by_test_id("mock-site").filter(has_text="Warehouse A")


def scan_warehouse(page: Page) -> Locator:
    card = wh_card(page)
    card.get_by_role("button", name="Find cameras").click()
    expect(card.get_by_text("Scanning the site network…")).to_be_visible()
    expect(card.get_by_role("table", name="Devices found")).to_be_visible()
    return card


def device_row(card: Locator, address: str) -> Locator:
    return card.get_by_role("row").filter(has_text=address)


def login_to_devices(card: Locator) -> None:
    card.get_by_label("Camera login user").fill("viewer")
    card.get_by_label("Camera login password").fill("not-a-real-password")
    card.get_by_role("button", name="Test login").click()


def test_mockup_find_cameras_flow(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    card = scan_warehouse(page)
    expect(card).to_contain_text("No network scan runs: the devices below are examples.")
    expect(card).to_contain_text(
        "Some cameras do not answer a scan (older models, or the standard switched off). "
        "Add those by hand in the camera list."
    )
    expect(card.get_by_role("row")).not_to_have_count(0)
    assert card.get_by_role("row").count() >= 5  # header + at least 4 devices
    expect(device_row(card, "192.168.10.11")).to_contain_text("Already added")
    for text in ("IP camera (bullet)", "IP camera (dome)", "Recorder, 16 channels"):
        expect(card).to_contain_text(text)
    card.get_by_label("Select 192.168.10.12").check()
    card.get_by_label("Select 192.168.10.13").check()
    card.get_by_label("Name for 192.168.10.12").fill("dock_door_2")
    card.get_by_label("Name for 192.168.10.13").fill("aisle_dome_1")
    login_to_devices(card)
    expect(card.get_by_label("Camera login password")).to_have_value("")
    expect(device_row(card, "192.168.10.12")).to_contain_text("Reachable — 2 streams found")
    expect(device_row(card, "192.168.10.13")).to_contain_text("Reachable — 2 streams found")
    card.get_by_role("button", name="Add selected").click()
    expect(page.get_by_text("2 cameras added")).to_be_visible()
    card = wh_card(page)
    expect(card).to_contain_text("dock_door_2")
    expect(card).to_contain_text("aisle_dome_1")
    assert "not-a-real-password" not in page.content()
    tab(page, "Zones").click()
    zones = page.locator("#panel-zones")
    zones.get_by_label("Site", exact=True).select_option(label="Warehouse A")
    expect(zones.get_by_label("Camera", exact=True).locator("option")).to_have_text(
        ["wh_dock", "dock_door_2", "aisle_dome_1"]
    )
    page.reload()
    tab(page, "Sites").click()
    expect(wh_card(page)).not_to_contain_text("dock_door_2")


def test_mockup_find_cameras_login_failed(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    card = scan_warehouse(page)
    card.get_by_label("Select 192.168.10.14").check()
    login_to_devices(card)
    expect(device_row(card, "192.168.10.14")).to_contain_text("Login failed")
    card.get_by_role("button", name="Add selected").click()
    expect(card.get_by_role("alert").filter(has_text="No reachable")).to_be_visible()
    expect(wh_card(page).get_by_label(re.compile("^Name for"))).not_to_have_count(0)
    expect(page.get_by_text(re.compile(r"^\d+ cameras? added$"))).to_have_count(0)


def test_mockup_find_cameras_names_validated(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    card = scan_warehouse(page)
    card.get_by_label("Select 192.168.10.12").check()
    card.get_by_label("Select 192.168.10.13").check()
    login_to_devices(card)
    expect(device_row(card, "192.168.10.13")).to_contain_text("Reachable")
    card.get_by_label("Name for 192.168.10.12").fill("wh_dock")
    card.get_by_role("button", name="Add selected").click()
    expect(card.get_by_role("alert").filter(has_text="already")).to_be_visible()
    card.get_by_label("Name for 192.168.10.12").fill("bad name!")
    card.get_by_role("button", name="Add selected").click()
    expect(card.get_by_role("alert").filter(has_text="letters, numbers")).to_be_visible()
    card.get_by_label("Name for 192.168.10.12").fill("same_name")
    card.get_by_label("Name for 192.168.10.13").fill("same_name")
    card.get_by_role("button", name="Add selected").click()
    expect(card.get_by_role("alert").filter(has_text="already")).to_be_visible()
    expect(page.get_by_text(re.compile(r"^\d+ cameras? added$"))).to_have_count(0)
    expect(card.locator(".cam-scroll").get_by_text("same_name")).to_have_count(0)


def test_mockup_find_cameras_hidden_for_supervisor(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    tab(page, "Sites").click()
    expect(page.get_by_role("button", name="Find cameras").first).to_be_visible()
    page.get_by_label("Viewing as").select_option("Supervisor")
    expect(page.get_by_role("button", name="Find cameras")).to_have_count(0)


def test_mockup_find_cameras_no_brand_names(page: Page, console_url: str) -> None:
    open_mockup(page, console_url)
    scan_warehouse(page)
    text = page.locator("body").inner_text()
    for brand in ("Hikvision", "Dahua", "Axis", "Hanwha", "Reolink"):
        assert brand.lower() not in text.lower()


def test_window_config_error_shown_in_sites_panel(
    page: Page, console_url: str, server: LiveServer
) -> None:
    """A wrong package or live_window_hours shows in the Sites panel like other config errors."""
    records = server.app.state.site_records
    _, window, error = site_window("platinum", 36)
    records["warehouse-a"] = replace(
        records["warehouse-a"], package="platinum", live_window_hours=window, window_error=error
    )
    login(page, console_url)
    warehouse = page.get_by_test_id("site-row").filter(has_text="Warehouse A")
    expect(warehouse).to_contain_text("Config error")
    expect(warehouse).to_contain_text("unknown package 'platinum'")
    expect(warehouse).to_contain_text("live_window_hours must be 12 or 24")
    construction = page.get_by_test_id("site-row").filter(has_text="Construction B")
    expect(construction).not_to_contain_text("Config error")
