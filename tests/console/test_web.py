"""Server-rendered console pages: auth gate, security headers, escaping (no browser needed)."""

import html
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sitewatch.console.settings import ConsoleSettings
from sitewatch.console.web import local_time
from tests.conftest import FakeClock, valid_incident_kwargs
from tests.console import test_operator_api as _api
from tests.console.test_operator_api import Ingest, login

# Reuse the operator-API fixtures (real login + real ingest with site keys).
authed = _api.authed
ingest = _api.ingest
seeded = _api.seeded

PAGES = ["/", "/live", "/video", "/noise", "/results", "/audit", "/next-phase"]
WEB_DIR = Path(__file__).resolve().parents[2] / "src" / "sitewatch" / "console"


@pytest.mark.parametrize("path", PAGES)
def test_pages_redirect_to_login_without_session(client: TestClient, path: str) -> None:
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_login_page_is_public_with_form(client: TestClient) -> None:
    r = client.get("/login")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert 'action="/login"' in r.text and 'method="post"' in r.text


def test_login_page_redirects_when_signed_in(authed: TestClient) -> None:
    r = authed.get("/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


@pytest.mark.parametrize("path", PAGES)
def test_pages_render_with_security_headers(authed: TestClient, path: str) -> None:
    r = authed.get(path)
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    for directive in (
        "default-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "img-src 'self'",
    ):
        assert directive in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert "<main" in r.text


def test_login_page_and_api_carry_csp(client: TestClient, authed: TestClient) -> None:
    assert "default-src 'self'" in client.get("/login").headers["content-security-policy"]
    assert "default-src 'self'" in authed.get("/api/v1/sites").headers["content-security-policy"]


def test_static_assets_served(client: TestClient) -> None:
    css = client.get("/static/css/app.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    js = client.get("/static/js/console.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]


def test_header_shows_tonight_numbers(authed: TestClient, seeded: None, clock: FakeClock) -> None:
    clock.advance(60)  # seeded incidents start exactly "now"; the window is [now-12h, now)
    text = re.sub(r"<[^>]+>", "", authed.get("/").text)
    assert re.search(r"\d+ motion triggers → 2 alerts · 1 review\b", text)
    assert not re.search(r"1 reviews", text)


def test_header_pluralizes_reviews(authed: TestClient, ingest: Ingest, clock: FakeClock) -> None:
    ingest.incident("r-1", verdict="REVIEW")
    ingest.incident("r-2", verdict="REVIEW", camera="gate")
    clock.advance(60)
    text = re.sub(r"<[^>]+>", "", authed.get("/").text)
    assert re.search(r"→ 0 alerts · 2 reviews", text)


def test_demo_time_badge_only_when_present(authed: TestClient, ingest: Ingest) -> None:
    ingest.incident("plain", verdict="ALERT")
    assert 'data-testid="demo-time" hidden' in authed.get("/").text
    ingest.incident("demo", verdict="ALERT", demo_time=True)
    assert 'data-testid="demo-time" hidden' not in authed.get("/").text


def test_noise_page_counts_definition_and_dismissed(authed: TestClient, seeded: None) -> None:
    text = authed.get("/noise").text
    plain = html.unescape(re.sub(r"<[^>]+>", "", text))
    assert (
        "A motion trigger is the camera's motion sensor switching on, counted at most once "
        "per 30\u00a0s per camera, like a typical NVR motion alarm with a cooldown." in plain
    )
    assert "Motion only means a motion trigger with no object detected on that camera" in plain
    assert "</strong> =" not in text and "OFF→ON" not in text
    assert '<p class="dcard-reason">cat</p>' in text  # the dismissed reason from the seed
    assert "No dismissed events" not in text


def test_user_text_is_escaped_on_server_pages(
    authed: TestClient,
    ingest: Ingest,
) -> None:
    evil = "<script>alert(1)</script>"
    ingest.incident("x-1", verdict="DISMISSED", reasons=[evil], camera="c<i>1</i>")
    ingest.incident("x-2", verdict="ALERT")
    r = authed.post(
        "/api/v1/incidents/x-2/actions",
        json={
            "action": "escalate",
            "note": evil,
            "seen_verdict": "ALERT",
            "seen_incident_id": "x-2",
        },
    )
    assert r.status_code == 200
    for path in ("/noise", "/audit"):
        text = authed.get(path).text
        assert evil not in text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "c<i>1</i>" not in authed.get("/noise").text


def test_results_empty_state(authed: TestClient) -> None:
    assert "No scoring report yet" in authed.get("/results").text


def test_next_phase_is_labelled_mockup(authed: TestClient) -> None:
    text = authed.get("/next-phase").text
    assert "Next phase — not live" in text
    assert 'role="tablist"' in text
    assert "Viewing as" in text
    for label in ("Login", "Users", "Sites", "Zones", "Rules", "Alert routing"):
        assert f">{label}<" in text


MOCKUP_SCRIPTS = (
    "next_phase",
    "mockup/login",
    "mockup/users",
    "mockup/sites",
    "mockup/find_cameras",
    "mockup/zones",
    "mockup/rules",
    "mockup/routing",
)


def test_next_phase_scripts_referenced_and_served(authed: TestClient) -> None:
    text = authed.get("/next-phase").text
    paths = [f"/static/js/{name}.js" for name in MOCKUP_SCRIPTS]
    positions = [text.index(f'src="{p}" defer') for p in paths]
    assert positions == sorted(positions)
    for p in paths:
        assert authed.get(p).status_code == 200


def test_audit_filters(authed: TestClient, seeded: None) -> None:
    authed.post(
        "/api/v1/incidents/alert-new/actions",
        json={"action": "acknowledge", "seen_verdict": "ALERT", "seen_incident_id": "alert-new"},
    )
    rows = authed.get("/audit").text.count('data-testid="audit-row"')
    assert rows >= 5
    only = authed.get("/audit", params={"action": "acknowledge"}).text
    assert only.count('data-testid="audit-row"') == 1
    by_incident = authed.get("/audit", params={"incident": "alert-new"}).text
    assert by_incident.count('data-testid="audit-row"') == 2  # created + acknowledge
    by_actor = authed.get("/audit", params={"actor": "op"}).text
    assert by_actor.count('data-testid="audit-row"') == 1
    assert authed.get("/audit", params={"action": "nope"}).status_code == 200


US_TIME = r"\d{1,2}:\d{2}:\d{2} (?:AM|PM)"


def test_audit_times_are_us_format(authed: TestClient, seeded: None) -> None:
    text = authed.get("/audit").text
    # Console clock: 2026-12-21 23:00 UTC. Audit rows are shown in UTC, labelled as such.
    assert re.search(r"12/21/2026</span> 11:00:00 PM <span class=\"tz\">UTC</span>", text)
    assert not re.search(r"\b2026-12-21\b|\b23:00:00\b", text)
    assert re.findall(US_TIME, text)


def test_noise_window_is_us_format(authed: TestClient) -> None:
    text = authed.get("/noise").text
    # 12-hour window ending at the console clock, 2026-12-21 23:00 UTC, with its date.
    assert "12/21/2026 11:00 AM – 11:00 PM UTC" in text
    assert "11:00–23:00" not in text


def test_noise_window_spanning_midnight_shows_both_dates(
    authed: TestClient, clock: FakeClock
) -> None:
    clock.advance(6 * 3600)  # now 2026-12-22 05:00 UTC
    text = authed.get("/noise").text
    assert "12/21/2026 5:00 PM – 12/22/2026 5:00 AM UTC" in text


def test_noise_per_site_rows_show_the_window_in_site_time(authed: TestClient, seeded: None) -> None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", authed.get("/noise").text))
    # The test sites are on UTC: the site-time column repeats the window in the site's zone.
    assert "Site time" in text
    assert "11:00 AM – 11:00 PM UTC" in text


def test_noise_counts_are_colored_only_when_above_zero(
    authed: TestClient, seeded: None, clock: FakeClock
) -> None:
    clock.advance(60)  # seeded incidents start exactly "now"; the window is [now-12h, now)
    text = authed.get("/noise").text
    assert not re.search(r'class="n-(alert|review)">0<', text)
    assert re.search(r'class="n-alert">[1-9]\d*<', text)


def test_login_support_line_comes_from_one_setting(
    client: TestClient, settings: ConsoleSettings, clock: FakeClock
) -> None:
    from dataclasses import replace

    from sitewatch.console.app import create_app
    from sitewatch.console.settings import SUPPORT_CONTACT_PLACEHOLDER

    assert SUPPORT_CONTACT_PLACEHOLDER == "[Support email]"
    assert settings.support_contact == SUPPORT_CONTACT_PLACEHOLDER
    text = client.get("/login").text
    assert "<dd>[Support email]</dd>" in text and "wardline.example" not in text
    with TestClient(
        create_app(replace(settings, support_contact="help@<b>x</b>.test"), clock)
    ) as c:
        assert "<dd>help@&lt;b&gt;x&lt;/b&gt;.test</dd>" in c.get("/login").text


def test_support_contact_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SITEWATCH_SUPPORT_CONTACT", "  (555) 010-0199  ")
    assert ConsoleSettings.from_env().support_contact == "(555) 010-0199"
    monkeypatch.setenv("SITEWATCH_SUPPORT_CONTACT", " ")
    assert ConsoleSettings.from_env().support_contact == "[Support email]"


def test_login_field_is_labeled_username(client: TestClient) -> None:
    assert '<label for="login-user">Username</label>' in client.get("/login").text


def test_openapi_title_is_the_product_name(client: TestClient) -> None:
    assert client.app.title == "Wardline Console"  # type: ignore[attr-defined]


def test_false_alarm_reasons_come_from_the_api_list(authed: TestClient) -> None:
    text = authed.get("/").text
    for reason in ("insect/spider", "authorized person", "other"):
        assert f'<option value="{reason}">' in text


def test_api_security_unchanged_for_pages(authed: TestClient, seeded: None) -> None:
    r = authed.post(
        "/api/v1/incidents/alert-new/actions",
        json={"action": "acknowledge", "seen_verdict": "ALERT", "seen_incident_id": "alert-new"},
        headers={"Origin": "http://evil.example"},
    )
    assert r.status_code == 403
    assert login(TestClient(authed.app), password="wrong").status_code == 401


def test_templates_have_no_inline_script_style_or_handlers() -> None:
    templates = sorted((WEB_DIR / "templates").glob("*.html"))
    scripts = sorted((WEB_DIR / "static" / "js").glob("*.js"))
    assert len(templates) >= 7 and len(scripts) >= 4  # never pass vacuously
    for path in templates:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text), path
        assert not re.search(r"\son[a-z]+\s*=", text), path
        assert not re.search(r"\sstyle\s*=", text), path
        assert "|safe" not in text.replace(" ", ""), path
    for path in scripts:
        text = path.read_text(encoding="utf-8")
        assert "innerHTML" not in text and "insertAdjacentHTML" not in text, path
        assert "eval(" not in text and "document.write" not in text, path


def test_local_time_falls_back_to_utc_on_overflow() -> None:
    far = datetime(9999, 12, 31, 23, 30, tzinfo=UTC)
    assert local_time(far, "Asia/Tokyo") == ("11:30 PM", "UTC")
    assert local_time(datetime(2026, 12, 22, 5, 40, tzinfo=UTC), "America/Chicago") == (
        "11:40 PM",
        "CST",
    )
    assert local_time(datetime(2026, 12, 22, 5, 40, tzinfo=UTC), "Not/AZone") == (
        "5:40 AM",
        "UTC",
    )


def test_noise_page_renders_extreme_timestamp(authed: TestClient, repo, clock: FakeClock) -> None:
    # Ingest clamps implausible times; a row stored by any other path must not 500 the page.
    from sitewatch.console.settings import SiteRecord
    from sitewatch.contracts import IncidentUpsert

    repo.upsert_sites([SiteRecord("warehouse-a", "Warehouse A", "warehouse", "Asia/Tokyo", "")])
    far = datetime(9999, 12, 31, 23, 30, tzinfo=UTC)
    body = valid_incident_kwargs(
        incident_id="far", site_id="warehouse-a", verdict="DISMISSED", started_at=far
    )
    repo.upsert_incident(IncidentUpsert(**body))
    noise = authed.get("/noise")
    assert noise.status_code == 200
    assert '11:30 PM <span class="tz">UTC</span>' in noise.text
    assert authed.get("/audit").status_code == 200


def test_noise_reduction_counts_alerts_and_review(
    authed: TestClient, ingest: Ingest, clock: FakeClock, hdr
) -> None:
    ingest.incident("a-1", verdict="ALERT")
    ingest.incident("r-1", verdict="REVIEW")
    times = [datetime(2026, 12, 21, 22, m, tzinfo=UTC).isoformat() for m in range(20)]
    r = authed.post(
        "/api/v1/ingest/motion",
        json={"site_id": "warehouse-a", "camera": "front", "trigger_times": times},
        headers=hdr("warehouse-a"),
    )
    assert r.json() == {"inserted": 20}
    clock.advance(120)
    text = authed.get("/noise").text
    # 1 - (1 alert + 1 review) / 20 triggers = 90 %, not the alert-only 95 %.
    assert re.search(r'data-testid="reduction">90%<', text)
    assert "alerts + review vs motion triggers, in this window" in text


def test_live_page_requires_login_and_audits(client: TestClient, authed: TestClient, repo) -> None:
    anon = client.get("/live", follow_redirects=False)
    assert anon.status_code == 303 and anon.headers["location"] == "/login"

    def opened() -> list[dict]:
        return [e for e in repo.list_audit(500) if e["action"] == "live_view_opened"]

    assert opened() == []
    r = authed.get("/live")
    assert r.status_code == 200
    assert "Live pictures, refreshed about every 2 seconds. Not recorded here." in r.text
    link = re.search(r'<a href="/live"[^>]*>Live cameras</a>', r.text)
    assert link is not None and 'aria-current="page"' in link.group(0)
    assert r.text.index(">Alerts</a>") < r.text.index(">Live cameras</a>")
    assert r.text.index(">Live cameras</a>") < r.text.index(">Noise vs alerts</a>")
    assert "/static/js/live.js" in r.text
    entries = opened()
    assert len(entries) == 1
    assert entries[0]["actor"] == "op"
    assert entries[0]["incident_id"] is None and entries[0]["detail"] == {}
    authed.get("/live")
    assert len(opened()) == 2


def test_video_page_requires_login_and_audits(client: TestClient, authed: TestClient, repo) -> None:
    anon = client.get("/video", follow_redirects=False)
    assert anon.status_code == 303 and anon.headers["location"] == "/login"

    def opened() -> list[dict]:
        return [e for e in repo.list_audit(500) if e["action"] == "live_video_opened"]

    assert opened() == []
    r = authed.get("/video")
    assert r.status_code == 200
    assert (
        "Live video from the site's cameras, about 1–2 seconds behind. Not recorded here." in r.text
    )
    link = re.search(r'<a href="/video"[^>]*>Live video</a>', r.text)
    assert link is not None and 'aria-current="page"' in link.group(0)
    assert r.text.index(">Live cameras</a>") < r.text.index(">Live video</a>")
    assert r.text.index(">Live video</a>") < r.text.index(">Noise vs alerts</a>")
    assert "/static/js/video.js" in r.text
    entries = opened()
    assert len(entries) == 1
    assert entries[0]["actor"] == "op"
    assert entries[0]["incident_id"] is None and entries[0]["detail"] == {}
    authed.get("/video")
    assert len(opened()) == 2


def test_audit_filters_see_past_the_newest_500_rows(
    authed: TestClient, seeded: None, repo, clock: FakeClock
) -> None:
    authed.post(
        "/api/v1/incidents/alert-new/actions",
        json={"action": "acknowledge", "seen_verdict": "ALERT", "seen_incident_id": "alert-new"},
    )
    for i in range(600):  # a live page left open for hours
        repo.add_audit("viewer", "live_view", detail={"site_id": f"s{i}"})
    assert len(repo.list_audit(500)) == 500
    rows = 'data-testid="audit-row"'
    assert authed.get("/audit", params={"action": "acknowledge"}).text.count(rows) == 1
    assert authed.get("/audit", params={"incident": "alert-new"}).text.count(rows) == 2
    assert authed.get("/audit", params={"actor": "OP"}).text.count(rows) == 1
    assert [e["action"] for e in repo.list_audit(5, action="acknowledge")] == ["acknowledge"]
    assert len(repo.list_audit(500, incident="ALERT-NEW")) == 2
    assert len(repo.list_audit(5, action="live_view", actor="view")) == 5


def test_noise_page_does_not_audit_archived_thumbnails(
    authed: TestClient, ingest: Ingest, repo, clock: FakeClock
) -> None:
    # Opening an archived incident is audited; listing it on Noise vs alerts is not an
    # opening, so its card shows no thumbnail (fetching one would write "archive viewed").
    ingest.incident("dis-live", verdict="DISMISSED", reasons=["cat"])
    ingest.media("dis-live", "snapshot")
    ingest.incident("dis-arch", verdict="DISMISSED", reasons=["fox"], camera="yard")
    ingest.media("dis-arch", "snapshot")
    snap = repo.get_media("dis-arch", "snapshot")
    assert repo.mark_archived("dis-arch", {"snapshot": snap.path}, clock.now())
    text = authed.get("/noise").text
    assert '<p class="dcard-reason">fox</p>' in text  # still listed, as the spec keeps it
    assert "/api/v1/incidents/dis-live/snapshot" in text
    assert "/api/v1/incidents/dis-arch/snapshot" not in text
    assert "In the Archive" in text
    assert repo.list_audit(action="archive viewed") == []
