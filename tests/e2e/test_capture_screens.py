"""The catalogue captures (docs/wardline/screens) claim nothing that was not measured.

Runs the real capture script for both looks into a temp folder and checks what each screenshot
showed: Results in its true empty state, no configuration error on the alerts or audit pages, a
false alarm only on an incident whose picture has no person, an audit trail with a moving clock
and the same rows in both looks, the mockup banner in view on Find cameras, and the same camera
names on the mockup as on the live pages.
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser

from tests.e2e import capture_screens as cs
from tests.e2e.support import Ingest, live_server

pytestmark = pytest.mark.e2e

SCRIPT = Path(cs.__file__)


@pytest.fixture(scope="module")
def facts(browser: Browser, tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict]:
    out = tmp_path_factory.mktemp("screens")
    cs.FACTS.clear()
    for look in cs.LOOKS:
        cs.capture_look(browser, out, look)
    yield dict(cs.FACTS)


def test_capture_never_writes_a_scoring_report() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = {
        a.name
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module == "sitewatch.sim.score"
        for a in n.names
    }
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert not imported and "seed_results" not in names


def test_results_shot_is_the_true_empty_state(facts: dict) -> None:
    for look in cs.LOOKS:
        f = facts[f"results-{look}"]
        assert f["results_empty"] and not f["scorecard"]
        assert "no scoring report yet" in f["text"].lower()
        assert "Measured on" not in f["text"]


def test_no_configuration_error_in_any_shot(facts: dict) -> None:
    for name, f in facts.items():
        assert not f["config_error"], name
        assert "is not defined" not in f["text"], name
    for look in cs.LOOKS:
        assert "Partly online" in facts[f"alerts-{look}"]["text"]


def test_false_alarm_is_on_an_incident_without_a_person(
    facts: dict, tmp_path: Path, browser: Browser
) -> None:
    with live_server(tmp_path) as srv:
        ingest = Ingest(srv.url, srv.clock)
        night = cs.seed_night(ingest, browser, cs.Ids())
        ingest.close()
    assert night.subjects[night.false_alarm] != "person"
    for look in cs.LOOKS:
        detail = facts[f"alerts-false-alarm-{look}"]["detail"]
        assert "Retail C" in detail and "possible person, low confidence" in detail
        assert "nobody" in facts[f"alerts-false-alarm-{look}"]["values"].lower()


def test_audit_clock_moves_and_rows_match_across_looks(facts: dict) -> None:
    rows = {look: facts[f"audit-{look}"]["audit"] for look in cs.LOOKS}
    assert rows["navy"] == rows["control-room"]
    when = [re.match(r"\S+ (\d+:\d\d:\d\d [AP]M)", r).group(1) for r in rows["navy"]]  # type: ignore[union-attr]
    most = max(when.count(t) for t in when)
    assert most <= 2, when
    assert not any("live" in r.lower() for r in rows["navy"][:3])


def test_find_cameras_shot_keeps_the_mockup_banner_in_view(facts: dict) -> None:
    for look in cs.LOOKS:
        f = facts[f"next-phase-find-cameras-{look}"]
        assert f["banner_in_view"] and f["find_status_in_view"]


def test_mockup_cameras_are_the_cameras_on_the_live_pages(facts: dict) -> None:
    sites = facts["next-phase-sites-navy"]["text"]
    live = facts["live-cameras-navy"]["text"]
    for site, cams in cs.SETUP_CAMERAS.items():
        for cam, _zones in cams:
            assert cam in sites, cam
            if site in cs.HEARTBEATS:  # Care D has no site box, so no live tile
                assert cam in live, cam
    assert {c for _s, c, *_ in cs.LIVE_CAMERAS} <= {
        c for cams in cs.SETUP_CAMERAS.values() for c, _z in cams
    }
