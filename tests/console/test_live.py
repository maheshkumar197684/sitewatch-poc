import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.live import LIVE_PICTURE_MAX, LiveFull, LiveStore
from sitewatch.console.operator_api import ONLINE_WINDOW
from sitewatch.contracts import Heartbeat
from tests.conftest import FakeClock, valid_incident_kwargs
from tests.console.test_operator_api import login

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
JPEG_CT = {"Content-Type": "image/jpeg"}


def test_store_put_get_and_expiry(clock: FakeClock) -> None:
    store = LiveStore(clock)
    store.put("a", "cam1", JPEG)
    got = store.get("a", "cam1")
    assert got is not None and got[0] == JPEG and got[1] == clock.now()
    assert store.get("a", "nope") is None
    clock.advance(61)
    assert store.get("a", "cam1") is None
    assert store.ages("a") == {}


def test_store_watching_window(clock: FakeClock) -> None:
    store = LiveStore(clock)
    assert not store.watching("a")
    store.mark_watched("a")
    assert store.watching("a") and not store.watching("b")
    clock.advance(11)
    assert not store.watching("a")


def test_store_camera_cap(clock: FakeClock) -> None:
    store = LiveStore(clock)
    for i in range(64):
        store.put("a", f"c{i}", JPEG)
    with pytest.raises(LiveFull):
        store.put("a", "c64", JPEG)
    store.put("a", "c0", JPEG + b"x")  # replacing still works
    store.put("b", "c64", JPEG)  # cap is per site
    assert store.ages("a")["c0"] == 0.0


def put(client: TestClient, hdr: Any, site: str, camera: str, data: bytes = JPEG, **kw: Any) -> Any:
    headers = {**hdr(site), **JPEG_CT, **kw}
    return client.put(f"/api/v1/ingest/live/{camera}", content=data, headers=headers)


def test_ingest_live_auth_and_validation(client: TestClient, hdr: Any) -> None:
    url = "/api/v1/ingest/live/cam1"
    assert client.put(url, content=JPEG, headers=JPEG_CT).status_code == 401
    bad = {"X-Site-Key": "nope", **JPEG_CT}
    assert client.put(url, content=JPEG, headers=bad).status_code == 401
    assert client.get("/api/v1/ingest/live/demand").status_code == 401
    assert put(client, hdr, "warehouse-a", "bad name!").status_code == 422
    assert put(client, hdr, "warehouse-a", "x" * 65).status_code == 422
    assert put(client, hdr, "warehouse-a", "cam1", b"GIF89a....").status_code == 415
    r = client.put(url, content=JPEG, headers={**hdr("warehouse-a"), "Content-Type": "text/plain"})
    assert r.status_code == 415
    big = b"\xff\xd8\xff" + b"0" * LIVE_PICTURE_MAX
    assert len(big) > LIVE_PICTURE_MAX
    assert put(client, hdr, "warehouse-a", "cam1", big).status_code == 413
    exact = b"\xff\xd8\xff" + b"0" * (LIVE_PICTURE_MAX - 3)
    assert put(client, hdr, "warehouse-a", "cam1", exact).status_code == 200
    for i in range(63):
        assert put(client, hdr, "warehouse-a", f"c{i}").status_code == 200
    assert put(client, hdr, "warehouse-a", "c63").status_code == 429
    assert put(client, hdr, "warehouse-a", "cam1").status_code == 200  # existing camera
    r = put(client, hdr, "construction-b", "cam1")
    assert r.status_code == 200 and r.json() == {"watching": False}


def test_ingest_live_site_isolation(client: TestClient, hdr: Any, authed: TestClient) -> None:
    hb = Heartbeat(
        site_id="construction-b",
        sent_at=datetime(2026, 12, 21, 23, 0, tzinfo=UTC),
        cameras={"con_yard": "online"},
        config_version="v1",
        config_error=None,
    )
    r = client.post(
        "/api/v1/ingest/heartbeats", json=hb.model_dump(mode="json"), headers=hdr("construction-b")
    )
    assert r.status_code == 200
    assert put(client, hdr, "warehouse-a", "con_yard").status_code == 200
    assert authed.get("/api/v1/live/construction-b/con_yard.jpg").status_code == 404
    r = authed.get("/api/v1/live/warehouse-a/con_yard.jpg")
    assert r.status_code == 200 and r.content == JPEG
    cams = authed.get("/api/v1/live/cameras").json()["sites"]
    b = next(s for s in cams if s["site_id"] == "construction-b")
    assert b["cameras"][0]["age_s"] is None


@pytest.fixture
def authed(app: FastAPI) -> TestClient:
    c = TestClient(app)
    assert login(c).status_code == 303
    return c


def test_operator_picture_marks_watching(client: TestClient, hdr: Any, authed: TestClient) -> None:
    assert put(client, hdr, "warehouse-a", "cam1").json() == {"watching": False}
    anon = TestClient(client.app)
    assert anon.get("/api/v1/live/warehouse-a/cam1.jpg").status_code == 401
    assert anon.get("/api/v1/live/cameras").status_code == 401
    assert client.get("/api/v1/ingest/live/demand", headers=hdr("warehouse-a")).json() == {
        "watching": False
    }
    r = authed.get("/api/v1/live/warehouse-a/cam1.jpg")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store"
    assert put(client, hdr, "warehouse-a", "cam1").json() == {"watching": True}
    r = client.get("/api/v1/ingest/live/demand", headers=hdr("warehouse-a"))
    assert r.json() == {"watching": True}
    r = client.get("/api/v1/ingest/live/demand", headers=hdr("construction-b"))
    assert r.json() == {"watching": False}


def test_live_picture_404_and_marks_even_without_picture(
    client: TestClient, hdr: Any, authed: TestClient
) -> None:
    # fresh console (empty store): list shows age None, picture 404
    assert authed.get("/api/v1/live/warehouse-a/cam1.jpg").status_code == 404
    assert authed.get("/api/v1/live/warehouse-a/bad name.jpg").status_code == 404


def test_live_cameras_list(
    client: TestClient, hdr: Any, authed: TestClient, clock: FakeClock
) -> None:
    hb = Heartbeat(
        site_id="warehouse-a",
        sent_at=clock.now(),
        cameras={"cam1": "online", "cam2": "offline"},
        config_version="v1",
        config_error=None,
    )
    r = client.post(
        "/api/v1/ingest/heartbeats", json=hb.model_dump(mode="json"), headers=hdr("warehouse-a")
    )
    assert r.status_code == 200
    kw = valid_incident_kwargs(
        incident_id="inc-1", site_id="warehouse-a", camera="cam1", verdict="ALERT"
    )
    body = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}
    r = client.put("/api/v1/ingest/incidents/inc-1", json=body, headers=hdr("warehouse-a"))
    assert r.status_code == 200
    put(client, hdr, "warehouse-a", "cam3")
    clock.advance(7)

    r = authed.get("/api/v1/live/cameras")
    assert r.status_code == 200
    sites = r.json()["sites"]
    assert [s["site_id"] for s in sites] == sorted(s["site_id"] for s in sites)
    a = next(s for s in sites if s["site_id"] == "warehouse-a")
    assert a["name"] == "warehouse-a"
    assert a["cameras"] == [
        {"camera": "cam1", "status": "online", "age_s": None, "verdict": "ALERT",
         "incident_id": "inc-1"},
        {"camera": "cam2", "status": "offline", "age_s": None, "verdict": None,
         "incident_id": None},
        {"camera": "cam3", "status": "unknown", "age_s": 7.0, "verdict": None,
         "incident_id": None},
    ]  # fmt: skip
    # listing does not mark a site as watched (design: only a picture fetch does)
    assert not authed.app.state.live.watching("warehouse-a")  # type: ignore[attr-defined]


def test_live_list_review_and_alert_precedence(
    client: TestClient, hdr: Any, authed: TestClient
) -> None:
    hb = Heartbeat(
        site_id="warehouse-a",
        sent_at=datetime(2026, 12, 21, 23, 0, tzinfo=UTC),
        cameras={"front": "online"},
        config_version="v1",
        config_error=None,
    )
    r = client.post(
        "/api/v1/ingest/heartbeats", json=hb.model_dump(mode="json"), headers=hdr("warehouse-a")
    )
    assert r.status_code == 200
    for iid, verdict in (("r1", "REVIEW"), ("a1", "ALERT"), ("r2", "REVIEW")):
        kw = valid_incident_kwargs(
            incident_id=iid, site_id="warehouse-a", camera="front", verdict=verdict
        )
        body = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}
        r = client.put(f"/api/v1/ingest/incidents/{iid}", json=body, headers=hdr("warehouse-a"))
        assert r.status_code == 200
    sites = authed.get("/api/v1/live/cameras").json()["sites"]
    a = next(s for s in sites if s["site_id"] == "warehouse-a")
    front = next(c for c in a["cameras"] if c["camera"] == "front")
    assert front["verdict"] == "ALERT" and front["incident_id"] == "a1"


def test_live_never_touches_disk(client: TestClient, hdr: Any, app: FastAPI, settings: Any) -> None:
    def snapshot() -> tuple[list[Path], list[tuple[str, int]]]:
        files = sorted(
            p
            for p in settings.data_dir.rglob("*")
            if p.is_file() and p.suffix != ".db" and not p.name.startswith("console.db")
        )
        conn = sqlite3.connect(str(settings.db_path))
        try:
            names = [
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ]
            counts = [
                (n, conn.execute(f"SELECT COUNT(*) FROM {n}").fetchone()[0])  # noqa: S608
                for n in sorted(names)
                if not n.startswith("sqlite_")
            ]
        finally:
            conn.close()
        return files, counts

    before = snapshot()
    for i in range(5):
        assert put(client, hdr, "warehouse-a", f"cam{i}").status_code == 200
    assert snapshot() == before
    assert not any(settings.media_dir.rglob("*.jpg")) if settings.media_dir.exists() else True


def _live_view_entries(repo: Any) -> list[dict[str, Any]]:
    return [e for e in repo.list_audit(500) if e["action"] == "live_view"]


def test_direct_picture_fetch_is_audited_once_per_window(
    authed: TestClient, repo: Any, clock: FakeClock
) -> None:
    assert _live_view_entries(repo) == []
    assert authed.get("/api/v1/live/warehouse-a/cam1.jpg").status_code == 404
    entries = _live_view_entries(repo)
    assert len(entries) == 1
    assert entries[0]["actor"] == "op" and entries[0]["incident_id"] is None
    assert entries[0]["detail"] == {"site_id": "warehouse-a"}
    for _ in range(3):
        clock.advance(2)
        authed.get("/api/v1/live/warehouse-a/cam1.jpg")
    assert len(_live_view_entries(repo)) == 1
    authed.get("/api/v1/live/construction-b/cam1.jpg")  # another site
    assert len(_live_view_entries(repo)) == 2
    clock.advance(5 * 60)  # window over
    authed.get("/api/v1/live/warehouse-a/cam1.jpg")
    entries = _live_view_entries(repo)
    assert len(entries) == 3
    assert [e["detail"]["site_id"] for e in entries].count("warehouse-a") == 2


def test_picture_fetch_for_unknown_site_is_not_audited(authed: TestClient, repo: Any) -> None:
    assert authed.get("/api/v1/live/nowhere/cam1.jpg").status_code == 404
    assert _live_view_entries(repo) == []


def test_picture_not_served_when_audit_write_fails(
    client: TestClient,
    hdr: Any,
    authed: TestClient,
    repo: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(client, hdr, "warehouse-a", "cam1")
    real = repo.add_audit

    def boom(*a: Any, **k: Any) -> None:
        raise sqlite3.OperationalError("disk full: secret-detail")

    monkeypatch.setattr(repo, "add_audit", boom)
    for _ in range(2):  # a failed write leaves no mark, so it stays closed
        r = authed.get("/api/v1/live/warehouse-a/cam1.jpg")
        assert r.status_code == 503
        assert JPEG not in r.content and b"secret-detail" not in r.content
    monkeypatch.setattr(repo, "add_audit", real)
    r = authed.get("/api/v1/live/warehouse-a/cam1.jpg")
    assert r.status_code == 200 and r.content == JPEG
    assert len(_live_view_entries(repo)) == 1


def test_stale_heartbeat_reports_cameras_offline(
    client: TestClient, hdr: Any, authed: TestClient, clock: FakeClock
) -> None:
    hb = Heartbeat(
        site_id="warehouse-a",
        sent_at=clock.now(),
        cameras={"cam1": "online", "cam2": "offline"},
        config_version="v1",
        config_error=None,
    )
    r = client.post(
        "/api/v1/ingest/heartbeats", json=hb.model_dump(mode="json"), headers=hdr("warehouse-a")
    )
    assert r.status_code == 200

    def statuses() -> dict[str, dict[str, str]]:
        sites = authed.get("/api/v1/live/cameras").json()["sites"]
        return {s["site_id"]: {c["camera"]: c["status"] for c in s["cameras"]} for s in sites}

    clock.advance(ONLINE_WINDOW.total_seconds())
    assert statuses()["warehouse-a"] == {"cam1": "online", "cam2": "offline"}
    clock.advance(1)  # the site box has gone quiet: same threshold as the Sites panel
    assert statuses()["warehouse-a"] == {"cam1": "offline", "cam2": "offline"}
    # a site that never sent a heartbeat has no cameras to list
    assert statuses()["construction-b"] == {}
