import json
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.db import Repository
from sitewatch.console.settings import (
    DEFAULT_WINDOW_HOURS,
    PACKAGE_WINDOWS,
    ConsoleSettings,
    SiteRecord,
)
from sitewatch.console.setup_mockup import build_setup_seed
from sitewatch.contracts import IncidentUpsert
from sitewatch.site_agent.config import load_sites
from tests.conftest import valid_incident_kwargs
from tests.console.conftest import START
from tests.console.test_operator_api import login

SITES_DIR = Path("config/sites")
TEMPLATES_DIR = Path("config/rules/templates")
ERROR = {"sites": [], "error": "Site configuration not available"}


def _sites(seed: dict[str, object]) -> list[dict[str, object]]:
    return seed["sites"]  # type: ignore[return-value]


def test_seed_contains_every_real_rule() -> None:
    seed = build_setup_seed(SITES_DIR, TEMPLATES_DIR, {})
    sites = _sites(seed)
    assert [s["site_id"] for s in sites] == ["care-d", "construction-b", "retail-c", "warehouse-a"]
    real = {r.id for s in load_sites(SITES_DIR, TEMPLATES_DIR).values() for r in s.rules}
    got = {r["id"] for s in sites for r in s["rules"]}  # type: ignore[attr-defined]
    assert got == real
    con = next(s for s in sites if s["site_id"] == "construction-b")
    rule = next(r for r in con["rules"] if r["id"] == "CON-01")  # type: ignore[attr-defined]
    assert rule["objects"] == ["person"]
    assert rule["zones"] == ["perimeter", "equipment_yard"]
    assert rule["min_duration_s"] == 5


def test_seed_has_no_secrets() -> None:
    text = json.dumps(build_setup_seed(SITES_DIR, TEMPLATES_DIR, {}))
    for bad in ("key_hash", "rtsp://", "password", "$argon2"):
        assert bad not in text


def test_seed_missing_dirs(tmp_path: Path) -> None:
    assert build_setup_seed(None, None, {}) == ERROR
    assert build_setup_seed(tmp_path / "nope", tmp_path / "nope2", {}) == ERROR


def test_seed_bad_yaml(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("name: [", encoding="utf-8")
    out = build_setup_seed(tmp_path, TEMPLATES_DIR, {})
    assert out == ERROR
    assert "bad.yaml" not in json.dumps(out)


def test_snapshot_mapping() -> None:
    seed = build_setup_seed(SITES_DIR, TEMPLATES_DIR, {("construction-b", "con_yard"): "inc-1"})
    cams = {
        (s["site_id"], c["name"]): c["snapshot_incident_id"]
        for s in _sites(seed)
        for c in s["cameras"]  # type: ignore[attr-defined]
    }
    assert cams[("construction-b", "con_yard")] == "inc-1"
    assert all(v is None for k, v in cams.items() if k != ("construction-b", "con_yard"))


def test_latest_snapshot_by_camera(repo: Repository) -> None:
    def add(iid: str, minutes: int, snap: bool) -> None:
        at = START + timedelta(minutes=minutes)
        repo.upsert_incident(
            IncidentUpsert(
                **valid_incident_kwargs(
                    incident_id=iid,
                    site_id="warehouse-a",
                    camera="cam1",
                    started_at=at,
                    updated_at=at,
                )
            ),
            at,
        )
        if snap:
            assert repo.save_media(iid, "warehouse-a", "snapshot", f"{iid}.jpg", 10)

    add("old", 0, True)
    add("new", 10, True)
    add("newest-no-snap", 20, False)
    assert repo.latest_snapshot_by_camera() == {("warehouse-a", "cam1"): "new"}


def test_mockup_endpoint_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/mockup/setup").status_code == 401


def test_mockup_endpoint_ok(settings: ConsoleSettings, clock: object) -> None:
    from sitewatch.console.app import create_app

    s = replace(settings, setup_sites_dir=SITES_DIR, setup_templates_dir=TEMPLATES_DIR)
    app: FastAPI = create_app(s, clock)  # type: ignore[arg-type]
    c = TestClient(app)
    assert login(c).status_code == 303
    r = c.get("/api/v1/mockup/setup")
    assert r.status_code == 200
    assert len(r.json()["sites"]) == 4
    assert r.json()["error"] is None


def test_seed_package_and_window_from_site_records() -> None:
    rec = SiteRecord("warehouse-a", "Warehouse A", "warehouse", "UTC", "", "alert", 12)
    seed = build_setup_seed(SITES_DIR, TEMPLATES_DIR, {}, {"warehouse-a": rec})
    by_id = {s["site_id"]: s for s in _sites(seed)}
    assert (by_id["warehouse-a"]["package"], by_id["warehouse-a"]["live_window_hours"]) == (
        "alert",
        12,
    )
    assert (by_id["care-d"]["package"], by_id["care-d"]["live_window_hours"]) == (None, 24)
    assert "key_hash" not in json.dumps(seed)


SITES_JS = Path("src/sitewatch/console/static/js/mockup/sites.js")


def test_mockup_package_windows_match_settings() -> None:
    # The mockup's Package select fills the window from its own copy of these numbers.
    js = SITES_JS.read_text(encoding="utf-8")
    table = re.search(r"const PACKAGE_WINDOWS = \{([^}]*)\};", js)
    default = re.search(r"const DEFAULT_WINDOW_HOURS = (\d+);", js)
    assert table is not None and default is not None
    pairs = re.findall(r"(\w+)\s*:\s*(\d+)", table.group(1))
    assert {k: int(v) for k, v in pairs} == PACKAGE_WINDOWS
    assert int(default.group(1)) == DEFAULT_WINDOW_HOURS
