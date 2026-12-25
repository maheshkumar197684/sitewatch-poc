"""Task A5: the evidence download, one zip with the photo, the clip and a details sheet."""

import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.db import Repository, StoredIncident
from sitewatch.console.evidence import build_evidence_zip, evidence_filename
from sitewatch.contracts import Verdict
from tests.console.test_archive_api import Archived
from tests.console.test_operator_api import JPEG, MP4, Ingest, login

CHI = "America/Chicago"
# 2026-12-22 04:42 UTC is 10:42 PM on 12/21 in Chicago (CST, UTC-6).
RECEIVED = datetime(2026, 12, 22, 4, 42, tzinfo=UTC)
IID = "3f2a9c1e-7b4d-4e0a-9f1b-2c3d4e5f6a7b"


def make_incident(**over: Any) -> StoredIncident:
    base: dict[str, Any] = {
        "incident_id": IID,
        "site_id": "warehouse-a",
        "camera": "loading-dock",
        "seq": 3,
        "verdict": Verdict.ALERT,
        "priority": "high",
        "labels": ["person"],
        "top_score": 0.91,
        "rule_ids": ["after-hours-person"],
        "reasons": ["person in the yard after hours"],
        "frigate_event_ids": ["1766378520.1-abc"],
        "started_at": datetime(2026, 12, 22, 4, 41, 50, tzinfo=UTC),
        "updated_at": datetime(2026, 12, 22, 4, 42, tzinfo=UTC),
        "ended_at": None,
        "condition_met_at": None,
        "received_at": RECEIVED,
        "first_alert_received_at": RECEIVED,
        "demo_time": False,
        "status": "acknowledged",
        "description": "One person walks along the fence toward the gate.",
        "first_received_at": RECEIVED,
        "handled_at": datetime(2026, 12, 22, 4, 45, tzinfo=UTC),
        "archived_at": datetime(2026, 12, 23, 5, 0, tzinfo=UTC),
        "local_day": "2026-12-21",
    }
    base.update(over)
    return StoredIncident(**base)


HISTORY: list[dict[str, Any]] = [
    {
        "id": 1,
        "at": RECEIVED,
        "actor": "system:warehouse-a",
        "action": "incident created",
        "incident_id": IID,
        "detail": {"verdict": "ALERT"},
    },
    {
        "id": 2,
        "at": datetime(2026, 12, 22, 4, 45, tzinfo=UTC),
        "actor": "guard",
        "action": "acknowledge",
        "incident_id": IID,
        "detail": {"note": "Called the site lead", "reason": None, "previous_status": "open"},
    },
]


def unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {i.filename: zf.read(i) for i in zf.infolist()}


def media_files(tmp_path: Path) -> tuple[Path, Path]:
    snap, clip = tmp_path / "snapshot.jpg", tmp_path / "clip.mp4"
    snap.write_bytes(JPEG)
    clip.write_bytes(MP4)
    return snap, clip


# --- the zip itself ------------------------------------------------------------------------


def test_evidence_zip_contents(tmp_path: Path) -> None:
    snap, clip = media_files(tmp_path)
    data = build_evidence_zip(make_incident(), "Warehouse A", CHI, HISTORY, snap, clip)
    files = unzip(data)
    assert sorted(files) == ["clip.mp4", "details.json", "details.txt", "snapshot.jpg"]
    assert files["snapshot.jpg"] == JPEG and files["clip.mp4"] == MP4
    text = files["details.txt"].decode("utf-8")
    for expected in (
        IID,
        "Warehouse A",
        "loading-dock",
        "12/21/2026 10:42 PM CST",
        "2026-12-22T04:42:00+00:00",  # and the UTC ISO time
        "ALERT",
        "Acknowledged",
        "person in the yard after hours",
        "after-hours-person",
        "One person walks along the fence toward the gate.",
    ):
        assert expected in text, expected
    # Every history row: its time, its action, its account and its note.
    assert "Incident created" in text and "system:warehouse-a" in text
    assert "12/21/2026 10:45 PM CST" in text and "guard" in text
    assert "Called the site lead" in text


def test_evidence_zip_without_media() -> None:
    data = build_evidence_zip(make_incident(), "Warehouse A", CHI, HISTORY, None, None)
    files = unzip(data)
    assert sorted(files) == ["details.json", "details.txt"]
    text = files["details.txt"].decode("utf-8")
    assert "No snapshot was saved for this incident." in text
    assert "No clip was saved for this incident." in text


def test_text_is_deflated_and_media_stored(tmp_path: Path) -> None:
    snap, clip = media_files(tmp_path)
    data = build_evidence_zip(make_incident(), "Warehouse A", CHI, HISTORY, snap, clip)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        kinds = {i.filename: i.compress_type for i in zf.infolist()}
        assert zf.testzip() is None
    assert kinds == {
        "snapshot.jpg": zipfile.ZIP_STORED,
        "clip.mp4": zipfile.ZIP_STORED,
        "details.txt": zipfile.ZIP_DEFLATED,
        "details.json": zipfile.ZIP_DEFLATED,
    }


def test_details_json_holds_the_same_data(tmp_path: Path) -> None:
    snap, clip = media_files(tmp_path)
    data = build_evidence_zip(
        make_incident(),
        "Warehouse A",
        CHI,
        HISTORY,
        snap,
        clip,
        generated_by="guard",
        generated_at=datetime(2026, 12, 25, 15, 0, tzinfo=UTC),
    )
    doc = json.loads(unzip(data)["details.json"])
    inc = doc["incident"]
    assert inc["incident_id"] == IID and inc["camera"] == "loading-dock"
    assert inc["verdict"] == "ALERT" and inc["status"] == "acknowledged"
    assert inc["first_received_at"] == "2026-12-22T04:42:00+00:00"
    assert inc["reasons"] == ["person in the yard after hours"]
    assert doc["site"] == {"site_id": "warehouse-a", "name": "Warehouse A", "timezone": CHI}
    assert [h["action"] for h in doc["history"]] == ["incident created", "acknowledge"]
    assert doc["history"][1]["at"] == "2026-12-22T04:45:00+00:00"
    assert doc["history"][1]["detail"]["note"] == "Called the site lead"
    assert doc["files"]["snapshot"]["included"] is True
    assert doc["files"]["snapshot"]["name"] == "snapshot.jpg"
    assert doc["files"]["snapshot"]["bytes"] == len(JPEG)
    assert len(doc["files"]["snapshot"]["sha256"]) == 64
    assert doc["generated_by"] == "guard"
    assert doc["generated_at"] == "2026-12-25T15:00:00+00:00"
    text = unzip(data)["details.txt"].decode("utf-8")
    assert doc["files"]["clip"]["sha256"] in text
    assert "12/25/2026 9:00 AM CST" in text and "guard" in text


def test_missing_file_is_named_on_the_sheet(tmp_path: Path) -> None:
    gone = tmp_path / "gone.jpg"  # recorded, but no longer on disk
    data = build_evidence_zip(
        make_incident(), "Warehouse A", CHI, HISTORY, None, None, missing=("snapshot",)
    )
    files = unzip(data)
    assert sorted(files) == ["details.json", "details.txt"]
    text = files["details.txt"].decode("utf-8")
    assert "Snapshot: missing" in text
    assert "No clip was saved for this incident." in text
    doc = json.loads(files["details.json"])
    assert doc["files"]["snapshot"] == {"included": False, "state": "missing"}
    assert doc["files"]["clip"] == {"included": False, "state": "not saved"}
    # A path handed in that has gone by the time the zip is built: missing, not a crash.
    data = build_evidence_zip(make_incident(), "Warehouse A", CHI, HISTORY, gone, None)
    assert sorted(unzip(data)) == ["details.json", "details.txt"]
    assert "Snapshot: missing" in unzip(data)["details.txt"].decode("utf-8")


def test_demo_clock_is_said_on_the_sheet() -> None:
    text = unzip(
        build_evidence_zip(make_incident(demo_time=True), "Warehouse A", CHI, [], None, None)
    )["details.txt"].decode("utf-8")
    assert "demo clock" in text
    assert "No actions recorded." in text


def test_evidence_filename_uses_site_local_time() -> None:
    inc = make_incident()
    assert evidence_filename(inc, CHI) == "wardline-warehouse-a-20261221-2242-3f2a9c1e.zip"
    assert evidence_filename(inc, "UTC") == "wardline-warehouse-a-20261222-0442-3f2a9c1e.zip"
    odd = make_incident(site_id='we"ird/../site', incident_id="ab")
    assert evidence_filename(odd, "UTC") == "wardline-we-ird-..-site-20261222-0442-ab.zip"


# --- the endpoint --------------------------------------------------------------------------


@pytest.fixture
def authed(app: FastAPI) -> TestClient:
    c = TestClient(app)
    assert login(c).status_code == 303
    return c


@pytest.fixture
def ingest(client: TestClient, hdr: Any) -> Ingest:
    return Ingest(client, hdr)


@pytest.fixture
def archived(ingest: Ingest, repo: Repository, clock: Any) -> Archived:
    return Archived(ingest, repo, clock)


def downloaded(repo: Repository) -> list[dict[str, Any]]:
    return repo.list_audit(action="evidence downloaded")


def evidence(c: TestClient, iid: str) -> Any:
    return c.get(f"/api/v1/incidents/{iid}/evidence.zip")


def test_evidence_download_is_audited(
    authed: TestClient, ingest: Ingest, archived: Archived, repo: Repository
) -> None:
    ingest.incident("a-1", verdict="ALERT")
    ingest.media("a-1", "snapshot")
    ingest.media("a-1", "clip")
    archived.add("a-1", "2026-12-02", existing=True)
    r = evidence(authed, "a-1")
    assert r.status_code == 200, r.text
    assert sorted(unzip(r.content)) == ["clip.mp4", "details.json", "details.txt", "snapshot.jpg"]
    (row,) = downloaded(repo)
    assert row["actor"] == "op" and row["incident_id"] == "a-1"
    assert row["detail"]["site_id"] == "warehouse-a"
    assert row["detail"]["files"] == ["snapshot.jpg", "clip.mp4"]
    # Not de-duplicated: every download is its own row.
    assert evidence(authed, "a-1").status_code == 200
    assert len(downloaded(repo)) == 2
    # The sheet's history is the action trail: no view or download rows.
    text = unzip(evidence(authed, "a-1").content)["details.txt"].decode("utf-8")
    assert "evidence downloaded" not in text.lower() and "archive viewed" not in text.lower()
    assert "Acknowledged" in text


def test_evidence_headers(authed: TestClient, archived: Archived) -> None:
    archived.add("a-1", "2026-12-02")
    r = evidence(authed, "a-1")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == (
        'attachment; filename="wardline-warehouse-a-20261202-2200-a-1.zip"'
    )
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_evidence_requires_session(
    client: TestClient, archived: Archived, repo: Repository
) -> None:
    archived.add("a-1", "2026-12-02")
    assert evidence(client, "a-1").status_code == 401
    assert downloaded(repo) == []


def test_live_incidents_can_be_downloaded(
    authed: TestClient, ingest: Ingest, repo: Repository
) -> None:
    """Spec: evidence download is on archived and on live incidents (same endpoint)."""
    ingest.incident("live-1", verdict="REVIEW")
    ingest.media("live-1", "snapshot")
    r = evidence(authed, "live-1")
    assert r.status_code == 200
    assert sorted(unzip(r.content)) == ["details.json", "details.txt", "snapshot.jpg"]
    assert len(downloaded(repo)) == 1
    assert repo.list_audit(action="archive viewed") == []


def test_unknown_and_invalid_ids(authed: TestClient, repo: Repository) -> None:
    assert evidence(authed, "nope").status_code == 404
    assert authed.get("/api/v1/incidents/..%2Fetc/evidence.zip").status_code in (404, 422)
    assert evidence(authed, "CON").status_code == 422
    assert downloaded(repo) == []


def test_missing_file_still_delivers_the_sheet(
    authed: TestClient, ingest: Ingest, archived: Archived, repo: Repository
) -> None:
    ingest.incident("a-1", verdict="ALERT")
    ingest.media("a-1", "snapshot")
    ingest.media("a-1", "clip")
    archived.add("a-1", "2026-12-02", existing=True)
    media = repo.get_media("a-1", "clip")
    assert media is not None
    Path(media.path).unlink()
    r = evidence(authed, "a-1")
    assert r.status_code == 200
    files = unzip(r.content)
    assert sorted(files) == ["details.json", "details.txt", "snapshot.jpg"]
    assert "Clip: missing" in files["details.txt"].decode("utf-8")
    (row,) = downloaded(repo)
    assert row["detail"]["files"] == ["snapshot.jpg"]
    assert row["detail"]["missing"] == ["clip"]


def test_media_path_outside_the_stores_is_not_included(
    authed: TestClient, ingest: Ingest, repo: Repository, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(JPEG + b"SECRET")
    ingest.incident("live-1", verdict="ALERT")
    ingest.media("live-1", "snapshot")
    repo._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE incident_media SET path=? WHERE incident_id='live-1'", (str(secret),)
    )
    repo._conn.commit()  # pyright: ignore[reportPrivateUsage]
    r = evidence(authed, "live-1")
    assert r.status_code == 200
    files = unzip(r.content)
    assert sorted(files) == ["details.json", "details.txt"]
    assert b"SECRET" not in r.content
    assert "Snapshot: missing" in files["details.txt"].decode("utf-8")


# --- line forgery (Ruling A5-2) ---------------------------------------------------------

LINE_BREAKS = ["\r", "\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
FORGED = "FORGED 12/21/2026 10:50 PM CST: Acknowledged, by chief"


@pytest.mark.parametrize("sep", LINE_BREAKS, ids=[f"U+{ord(c):04X}" for c in LINE_BREAKS])
def test_no_line_break_can_forge_a_sheet_line(sep: str) -> None:
    history = [dict(HISTORY[0]), dict(HISTORY[1])]
    history[1]["detail"] = {**HISTORY[1]["detail"], "note": f"ok{sep}  {FORGED}"}
    inc = make_incident(
        camera=f"dock{sep}{FORGED}",
        reasons=[f"person{sep}{FORGED}"],
        labels=[f"person{sep}{FORGED}"],
        description=None,  # multi-line by design: split with splitlines() and indented
    )
    text = unzip(build_evidence_zip(inc, "Warehouse A", CHI, history, None, None))[
        "details.txt"
    ].decode("utf-8")
    # str.splitlines() splits on every one of these; no line may start with the forged text.
    lines = text.splitlines()
    assert not any(line.lstrip().startswith("FORGED") for line in lines)
    assert all(ch not in text for ch in LINE_BREAKS if ch != "\n")
    assert f"ok {FORGED}" in text and f"dock {FORGED}" in text
