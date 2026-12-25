"""Task A2: archive mover, 2-year removal, late updates to archived incidents, media paths."""

import asyncio
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console import archive as archive_mod
from sitewatch.console.archive import ArchiveMover, archive_path
from sitewatch.console.db import Repository
from sitewatch.console.media import store_media
from sitewatch.contracts import IncidentUpsert, Verdict
from tests.conftest import FakeClock, valid_incident_kwargs
from tests.console.conftest import OPERATOR_PASSWORD

T = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)
SITE = "site-a"
IID = "inc-1"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 200


class Env:
    def __init__(self, tmp_path: Path, windows: dict[str, int] | None = None) -> None:
        self.clock = FakeClock(T)
        self.repo = Repository(tmp_path / "db" / "console.db", self.clock)
        self.media = tmp_path / "media"
        self.archive = tmp_path / "archive"
        self.windows: dict[str, int] = windows if windows is not None else {SITE: 12}
        self.mover = ArchiveMover(self.repo, self.media, self.archive, self.clock, self.windows)

    def add(
        self,
        iid: str = IID,
        site: str = SITE,
        verdict: str = "ALERT",
        with_media: bool = True,
        at: datetime | None = None,
    ) -> None:
        kw = valid_incident_kwargs(incident_id=iid, site_id=site, verdict=verdict)
        self.repo.upsert_incident(IncidentUpsert(**kw), at or self.clock.now())
        if with_media:
            for kind, name, data in (("snapshot", "snapshot.jpg", JPEG), ("clip", "clip.mp4", MP4)):
                p = store_media(self.media, site, iid, name, data)
                assert self.repo.save_media(iid, site, kind, str(p), len(data))

    def ack(self, iid: str = IID, verdict: Verdict = Verdict.ALERT) -> None:
        self.repo.apply_guard_action(
            iid,
            action="acknowledge",
            new_status="acknowledged",
            actor="op",
            note="",
            reason=None,
            seen_verdict=verdict,
        )

    def advance(self, delta: timedelta) -> None:
        self.clock.advance(delta.total_seconds())

    def folder(self, iid: str = IID, site: str = SITE) -> Path:
        inc = self.repo.get_incident(iid)
        assert inc is not None
        return archive_path(self.archive, site, inc.local_day, iid)

    def audits(self, action: str) -> list[dict[str, Any]]:
        return self.repo.list_audit(action=action)


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


# --- archive_path -------------------------------------------------------------------


def test_archive_path_layout(tmp_path: Path) -> None:
    p = archive_path(tmp_path, "warehouse-a", "2026-03-04", "inc-9")
    assert p == (tmp_path / "warehouse-a" / "2026" / "03" / "04" / "inc-9").resolve()


@pytest.mark.parametrize(
    ("site", "day", "iid"),
    [
        ("..", "2026-03-04", "i"),
        ("s", "2026-3-4", "i"),
        ("s", "../x", "i"),
        ("s", "2026-03-04", ".."),
    ],
)
def test_archive_path_rejects_bad_parts(tmp_path: Path, site: str, day: str, iid: str) -> None:
    with pytest.raises(ValueError):
        archive_path(tmp_path, site, day, iid)


# --- mover ----------------------------------------------------------------------------


def test_moves_handled_incident_after_window(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=11, minutes=59))
    assert env.mover.run_pass().moved == 0
    assert env.repo.get_incident(IID).archived_at is None  # type: ignore[union-attr]
    env.advance(timedelta(minutes=2))
    result = env.mover.run_pass()
    assert (result.moved, result.failed, result.error) == (1, 0, None)
    folder = env.folder()
    assert (folder / "snapshot.jpg").read_bytes() == JPEG
    assert (folder / "clip.mp4").read_bytes() == MP4
    assert _files(env.media) == []
    snap = env.repo.get_media(IID, "snapshot")
    assert snap is not None and Path(snap.path).resolve() == (folder / "snapshot.jpg").resolve()
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.archived_at == env.clock.now()
    (row,) = env.audits("archive moved")
    assert row["actor"] == "system" and row["detail"]["count"] == 1
    assert row["detail"]["incident_ids"] == [IID]


@pytest.mark.parametrize("status", ["open", "escalated"])
def test_open_and_escalated_never_move(tmp_path: Path, status: str) -> None:
    env = Env(tmp_path)
    env.add()
    if status == "escalated":
        env.repo.apply_guard_action(
            IID,
            action="escalate",
            new_status="escalated",
            actor="op",
            note="",
            reason=None,
            seen_verdict=Verdict.ALERT,
        )
    env.advance(timedelta(days=3))
    assert env.mover.run_pass().moved == 0
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == status and inc.archived_at is None
    assert len(_files(env.media)) == 2
    assert _files(env.archive) == []


def test_pass_recovers_after_copy_without_db_update(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    folder = env.folder()
    folder.mkdir(parents=True)
    shutil.copyfile(env.media / SITE / IID / "snapshot.jpg", folder / "snapshot.jpg")
    assert env.mover.run_pass().moved == 1
    assert sorted(p.name for p in _files(env.archive)) == ["clip.mp4", "snapshot.jpg"]
    assert _files(env.media) == []


def test_pass_deletes_leftover_source_after_db_update(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    folder = env.folder()
    folder.mkdir(parents=True)
    paths: dict[str, str] = {}
    for kind, name in (("snapshot", "snapshot.jpg"), ("clip", "clip.mp4")):
        shutil.copyfile(env.media / SITE / IID / name, folder / name)
        paths[kind] = str(folder / name)
    assert env.repo.mark_archived(IID, paths, env.clock.now())  # "crash" before delete
    assert len(env.repo.archived_with_source_left()) == 2
    result = env.mover.run_pass()
    assert result.moved == 0 and result.failed == 0
    assert _files(env.media) == []
    assert len(_files(env.archive)) == 2
    assert env.repo.archived_with_source_left() == []


def test_failed_copy_keeps_incident_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))

    def boom(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(archive_mod.shutil, "copyfile", boom)
    result = env.mover.run_pass()
    assert result.failed == 1 and result.moved == 0
    assert result.error is not None and "disk full" in result.error
    assert (env.media / SITE / IID / "snapshot.jpg").read_bytes() == JPEG
    assert (env.media / SITE / IID / "clip.mp4").read_bytes() == MP4
    assert env.repo.get_incident(IID).archived_at is None  # type: ignore[union-attr]
    status = env.mover.status()
    assert status.last_error is not None and "disk full" in status.last_error
    assert status.last_pass_at == env.clock.now()
    assert env.audits("archive moved") == []
    monkeypatch.undo()
    env.advance(timedelta(minutes=5))
    assert env.mover.run_pass().moved == 1
    assert env.mover.status().last_error is None


def test_window_change_applies_on_next_pass(tmp_path: Path) -> None:
    env = Env(tmp_path, windows={SITE: 24})
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 0
    env.windows[SITE] = 12
    assert env.mover.run_pass().moved == 1


def test_unknown_site_uses_default_window(tmp_path: Path) -> None:
    env = Env(tmp_path, windows={})
    env.add()
    env.ack()
    env.advance(timedelta(hours=23, minutes=59))
    assert env.mover.run_pass().moved == 0
    env.advance(timedelta(minutes=2))
    assert env.mover.run_pass().moved == 1


def test_incident_without_media_archives(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add(with_media=False)
    env.ack()
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    assert env.repo.get_incident(IID).archived_at is not None  # type: ignore[union-attr]


def test_dismissed_auto_closed_archives_from_arrival(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add(verdict="DISMISSED")
    env.advance(timedelta(hours=12, minutes=1))
    assert env.mover.run_pass().moved == 1


def test_removes_after_730_days(tmp_path: Path) -> None:
    env = Env(tmp_path)
    old_at = T
    env.add(iid="old", at=old_at)
    env.add(iid="young", at=old_at + timedelta(days=2))
    env.ack("old")
    env.ack("young")
    env.advance(timedelta(days=3))
    assert env.mover.run_pass().moved == 2
    old_folder, young_folder = env.folder("old"), env.folder("young")
    env.repo.add_audit("op", "ancient", at=env.clock.now() - timedelta(days=3))
    # Now: "old" is 731 days old, "young" 729; the "ancient" audit row is 731 days old.
    env.advance(timedelta(days=728))
    result = env.mover.run_pass()
    assert result.removed == 1
    assert env.repo.get_incident("old") is None
    assert env.repo.get_media("old", "snapshot") is None
    assert not old_folder.exists()
    assert not old_folder.parent.exists()  # empty day folder removed
    assert env.repo.get_incident("young") is not None
    assert len(_files(young_folder)) == 2
    (row,) = env.audits("archive removed")
    assert row["actor"] == "system" and row["detail"]["incident_ids"] == ["old"]
    assert env.audits("ancient") == []
    assert env.archive.exists()


def test_late_raise_returns_incident_to_live(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
    env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == "open" and inc.archived_at is None
    assert (env.media / SITE / IID / "snapshot.jpg").read_bytes() == JPEG
    assert (env.media / SITE / IID / "clip.mp4").read_bytes() == MP4
    assert _files(env.archive) == []
    snap = env.repo.get_media(IID, "snapshot")
    assert snap is not None and Path(snap.path).resolve().is_relative_to(env.media.resolve())
    (row,) = env.audits("archive returned")
    assert row["actor"] == f"system:{SITE}" and row["incident_id"] == IID
    # Live again: it is not archived while open, and is archived again once handled.
    env.advance(timedelta(days=2))
    assert env.mover.run_pass().moved == 0


def test_late_non_reopening_update_stays_archived(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
    env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == "acknowledged" and inc.archived_at is not None
    assert len(_files(env.archive)) == 2 and _files(env.media) == []


def test_return_recovers_on_next_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    env.mover.run_pass()

    def boom(*_a: Any, **_k: Any) -> None:
        raise OSError("io error")

    monkeypatch.setattr(archive_mod.shutil, "copyfile", boom)
    kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
    env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.archived_at is None
    assert len(_files(env.archive)) == 2  # files still referenced in the archive, still served
    monkeypatch.undo()
    env.mover.run_pass()
    assert _files(env.archive) == []
    assert len(_files(env.media)) == 2


def test_bytes_used_counts_archive(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.mover.status().bytes_used == 0
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    env.mover.run_pass()
    assert env.mover.status().bytes_used == len(JPEG) + len(MP4)


def test_start_runs_a_pass_and_stop_ends(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    mover = ArchiveMover(env.repo, env.media, env.archive, env.clock, env.windows, interval_s=3600)

    async def main() -> None:
        await mover.start()
        for _ in range(500):
            if mover.status().last_pass_at is not None:
                break
            await asyncio.sleep(0.01)
        await mover.stop()

    asyncio.run(main())
    assert env.repo.get_incident(IID).archived_at is not None  # type: ignore[union-attr]


# --- HTTP: late media and the media route ------------------------------------------------

HSITE = "construction-b"  # no package in the test sites.yaml -> 24 h window


def _login(c: TestClient) -> None:
    r = c.post("/login", data={"user": "op", "password": OPERATOR_PASSWORD}, follow_redirects=False)
    assert r.status_code == 303


def _inc_json(**over: Any) -> dict[str, Any]:
    kw = valid_incident_kwargs(**{"incident_id": IID, "site_id": HSITE, **over})
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}


def _archived_via_http(client: TestClient, app: FastAPI, hdr: Any, clock: FakeClock) -> Path:
    assert (
        client.put(
            f"/api/v1/ingest/incidents/{IID}", json=_inc_json(), headers=hdr(HSITE)
        ).status_code
        == 200
    )
    r = client.put(
        f"/api/v1/ingest/incidents/{IID}/snapshot",
        content=JPEG,
        headers={**hdr(HSITE), "Content-Type": "image/jpeg"},
    )
    assert r.status_code == 200
    repo: Repository = app.state.repo
    repo.apply_guard_action(
        IID,
        action="acknowledge",
        new_status="acknowledged",
        actor="op",
        note="",
        reason=None,
        seen_verdict=Verdict.ALERT,
    )
    clock.advance(timedelta(hours=25).total_seconds())
    assert app.state.archive.run_pass().moved == 1
    inc = repo.get_incident(IID)
    assert inc is not None
    return archive_path(app.state.archive_dir, HSITE, inc.local_day, IID)


def test_late_media_for_archived_incident_goes_to_archive(
    client: TestClient, app: FastAPI, hdr: Any, clock: FakeClock, settings: Any
) -> None:
    folder = _archived_via_http(client, app, hdr, clock)
    r = client.put(
        f"/api/v1/ingest/incidents/{IID}/clip",
        content=MP4,
        headers={**hdr(HSITE), "Content-Type": "video/mp4"},
    )
    assert r.status_code == 200
    assert (folder / "clip.mp4").read_bytes() == MP4
    assert not (Path(settings.media_dir) / HSITE / IID / "clip.mp4").exists()
    clip = app.state.repo.get_media(IID, "clip")
    assert Path(clip.path).resolve() == (folder / "clip.mp4").resolve()
    inc = app.state.repo.get_incident(IID)
    assert inc.archived_at is not None


def test_media_route_serves_archived_file(
    client: TestClient, app: FastAPI, hdr: Any, clock: FakeClock
) -> None:
    _archived_via_http(client, app, hdr, clock)
    _login(client)
    r = client.get(f"/api/v1/incidents/{IID}/snapshot")
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["cache-control"] == "private, no-store"


def test_media_route_rejects_path_outside_roots(
    client: TestClient, app: FastAPI, hdr: Any, tmp_path: Path
) -> None:
    assert (
        client.put(
            f"/api/v1/ingest/incidents/{IID}", json=_inc_json(), headers=hdr(HSITE)
        ).status_code
        == 200
    )
    outside = tmp_path / "elsewhere" / "snapshot.jpg"
    outside.parent.mkdir()
    outside.write_bytes(JPEG)
    assert app.state.repo.save_media(IID, HSITE, "snapshot", str(outside), len(JPEG))
    _login(client)
    assert client.get(f"/api/v1/incidents/{IID}/snapshot").status_code == 404


def test_app_has_archive_mover(app: FastAPI, settings: Any) -> None:
    assert isinstance(app.state.archive, ArchiveMover)
    assert Path(app.state.archive_dir) == Path(settings.archive_dir)
    assert os.fspath(app.state.archive_dir)


# --- fix round 1 ----------------------------------------------------------------------


def _fail_unlink_under(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    original = Path.unlink
    resolved = root.resolve()

    def flaky(self: Path, missing_ok: bool = False) -> None:
        if self.resolve().is_relative_to(resolved):
            raise OSError("file in use")
        original(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky)


def test_failed_source_delete_after_commit_still_counts_as_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    _fail_unlink_under(monkeypatch, env.media)
    result = env.mover.run_pass()
    assert (result.moved, result.failed, result.error) == (1, 0, None)
    assert env.mover.status().last_error is None
    (row,) = env.audits("archive moved")
    assert row["detail"]["incident_ids"] == [IID]
    assert env.repo.get_incident(IID).archived_at is not None  # type: ignore[union-attr]
    assert len(_files(env.media)) == 2  # the sources could not be deleted yet
    assert len(env.repo.archived_with_source_left()) == 2
    monkeypatch.undo()
    env.mover.run_pass()
    assert _files(env.media) == []
    assert env.repo.archived_with_source_left() == []


def test_removal_keeps_leftover_rows_whose_delete_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    _fail_unlink_under(monkeypatch, env.media)
    assert env.mover.run_pass().moved == 1  # sources left behind as leftovers
    env.advance(timedelta(days=731))
    result = env.mover.run_pass()  # the leftover deletes still fail during removal
    assert result.removed == 1
    assert env.repo.get_incident(IID) is None
    assert _files(env.archive) == []
    assert len(env.repo.archived_with_source_left()) == 2  # kept, so they are retried
    monkeypatch.undo()
    env.mover.run_pass()
    assert _files(env.media) == []
    assert env.repo.archived_with_source_left() == []


def test_removal_deletes_stale_leftover_files(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    env.mover.run_pass()
    # A stale leftover recorded for the incident (e.g. a copy a failed delete left behind).
    stale = env.media / SITE / IID / "snapshot.jpg"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(JPEG)
    env.repo._conn.execute(  # type: ignore[attr-defined]
        "INSERT INTO archive_leftovers (incident_id, path) VALUES (?,?)", (IID, str(stale))
    )
    assert env.repo.leftovers_for(IID) == [str(stale)]
    env.advance(timedelta(days=731))
    # Only the removal step sees it: make the general leftover sweep find nothing this pass.
    sweep = env.repo.archived_with_source_left
    env.repo.archived_with_source_left = lambda limit=200: []  # type: ignore[method-assign]
    try:
        assert env.mover.run_pass().removed == 1
    finally:
        env.repo.archived_with_source_left = sweep  # type: ignore[method-assign]
    assert not stale.exists()
    assert env.repo.archived_with_source_left() == []


# --- a missing file does not block the move (final review I1) -------------------------------


def test_missing_photo_still_archives_and_is_recorded_missing(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    (env.media / SITE / IID / "snapshot.jpg").unlink()  # lost; the incident folder remains
    result = env.mover.run_pass()
    assert (result.moved, result.failed, result.error) == (1, 0, None)
    assert env.mover.status().last_error is None  # no "Archive moves are failing" banner
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.archived_at is not None
    folder = env.folder()
    assert (folder / "clip.mp4").read_bytes() == MP4
    # Ruling F-4: the loss is recorded at move time. The row keeps its original live path, so
    # the sheet and the detail say "missing", and no archive row points at a file that is gone.
    snap = env.repo.get_media(IID, "snapshot")
    live = (env.media / SITE / IID / "snapshot.jpg").resolve()
    assert snap is not None and Path(snap.path).resolve() == live
    assert not (folder / "snapshot.jpg").exists()
    assert _files(env.media) == []
    assert env.repo.archived_with_source_left() == []
    # A later pass stays clean.
    env.advance(timedelta(minutes=5))
    assert env.mover.run_pass().failed == 0
    assert env.mover.status().last_error is None


def test_missing_photo_and_clip_still_archive(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    (env.media / SITE / IID / "snapshot.jpg").unlink()
    (env.media / SITE / IID / "clip.mp4").unlink()
    result = env.mover.run_pass()
    assert (result.moved, result.failed) == (1, 0)
    assert env.repo.get_media(IID, "clip") is not None


def test_gone_incident_folder_fails_the_move(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    shutil.rmtree(env.media / SITE / IID)  # the whole incident folder is gone: not "one file"
    result = env.mover.run_pass()
    assert (result.moved, result.failed) == (0, 1)
    assert result.error is not None and "folder" in result.error
    assert env.repo.get_incident(IID).archived_at is None  # type: ignore[union-attr]
    snap = env.repo.get_media(IID, "snapshot")
    assert snap is not None and Path(snap.path).resolve().is_relative_to(env.media.resolve())


def test_unreadable_incident_folder_fails_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    (env.media / SITE / IID / "snapshot.jpg").unlink()
    real_listdir = os.listdir

    def denied(path: Any = ".") -> list[str]:
        if Path(path).resolve() == (env.media / SITE / IID).resolve():
            raise PermissionError(13, "Permission denied")
        return real_listdir(path)

    monkeypatch.setattr(archive_mod.os, "listdir", denied)
    result = env.mover.run_pass()
    assert (result.moved, result.failed) == (0, 1)
    assert result.error is not None and "Permission denied" in result.error
    assert env.repo.get_incident(IID).archived_at is None  # type: ignore[union-attr]
    assert (env.media / SITE / IID / "clip.mp4").read_bytes() == MP4


# --- removal re-checks inside its delete (Ruling F-1, M1) -----------------------------------


def test_remove_incidents_skips_one_reopened_mid_pass(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    env.advance(timedelta(days=731))
    cutoff = env.clock.now() - timedelta(days=730)
    assert [i.incident_id for i in env.repo.due_for_removal(cutoff)] == [IID]
    # A late upsert reopens it between due_for_removal and remove_incidents.
    kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
    env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
    assert env.repo.remove_incidents([IID], env.clock.now(), cutoff) == []
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == "open"
    assert env.repo.get_media(IID, "snapshot") is not None
    assert env.audits("archive removed") == []


def test_remove_incidents_rechecks_the_age(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    too_early = env.clock.now() - timedelta(days=730)  # first received after this cutoff
    assert env.repo.remove_incidents([IID], env.clock.now(), too_early) == []
    assert env.repo.get_incident(IID) is not None
    assert env.repo.get_media(IID, "clip") is not None


# --- A2 carried: reopen during a move, failed delete after a return -------------------------


def test_reopen_during_move_unarchives_and_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    real_copy = archive_mod._copy_verified
    reopened: list[bool] = []

    def copy_then_reopen(src: Path, dst: Path) -> None:
        real_copy(src, dst)
        if not reopened:  # the late upsert lands after the copies, before the commit
            reopened.append(True)
            kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
            env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())

    monkeypatch.setattr(archive_mod, "_copy_verified", copy_then_reopen)
    result = env.mover.run_pass()
    assert (result.moved, result.failed) == (0, 0)
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == "open" and inc.archived_at is None
    # Its files stay live and the dropped copies are gone.
    assert (env.media / SITE / IID / "snapshot.jpg").read_bytes() == JPEG
    assert (env.media / SITE / IID / "clip.mp4").read_bytes() == MP4
    assert _files(env.archive) == []
    for kind in ("snapshot", "clip"):
        m = env.repo.get_media(IID, kind)
        assert m is not None and Path(m.path).resolve().is_relative_to(env.media.resolve())
    assert env.audits("archive moved") == []
    # Open incidents never move, however long they wait.
    env.advance(timedelta(days=3))
    assert env.mover.run_pass().moved == 0


def test_handled_again_during_move_is_not_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    real_copy = archive_mod._copy_verified

    def copy_then_ack(src: Path, dst: Path) -> None:
        real_copy(src, dst)
        env.ack()  # re-acknowledged: handled_at restarts, so the window restarts too

    monkeypatch.setattr(archive_mod, "_copy_verified", copy_then_ack)
    assert env.mover.run_pass().moved == 0
    assert env.repo.get_incident(IID).archived_at is None  # type: ignore[union-attr]
    assert _files(env.archive) == []
    assert len(_files(env.media)) == 2


def test_failed_delete_after_return_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    _fail_unlink_under(monkeypatch, env.archive)
    kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
    env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == "open" and inc.archived_at is None
    # The first file is copied back and re-pointed, but its archive copy cannot be deleted:
    # the return stops there and the delete is kept as a leftover row.
    assert len(env.repo.archived_with_source_left()) == 1
    # The next pass finishes the return (its delete fails too) and retries the first delete.
    result = env.mover.run_pass()
    assert result.failed >= 1  # the failing delete is reported, not hidden
    assert len(_files(env.media)) == 2
    assert len(_files(env.archive)) == 2  # still there: not yet deletable
    for kind in ("snapshot", "clip"):
        m = env.repo.get_media(IID, kind)
        assert m is not None and Path(m.path).resolve().is_relative_to(env.media.resolve())
    assert len(env.repo.archived_with_source_left()) == 2  # both kept, so both are retried
    assert env.repo.live_with_archived_media(str(env.archive.resolve()) + os.sep) == []
    monkeypatch.undo()
    env.mover.run_pass()
    assert _files(env.archive) == []
    assert env.repo.archived_with_source_left() == []
    assert (env.media / SITE / IID / "snapshot.jpg").read_bytes() == JPEG


# --- removal decides in the database first (Ruling F-2) -------------------------------------


def test_reopen_between_eligibility_and_removal_keeps_rows_and_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    env.advance(timedelta(days=731))
    real_due = env.repo.due_for_removal

    def due_then_reopen(cutoff: datetime, limit: int = 200) -> list[Any]:
        due = real_due(cutoff, limit)
        # A late upsert reopens it after it was found eligible, before it is removed.
        kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
        env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
        return due

    monkeypatch.setattr(env.repo, "due_for_removal", due_then_reopen)
    result = env.mover.run_pass()
    assert result.removed == 0
    inc = env.repo.get_incident(IID)
    assert inc is not None and inc.status == "open" and inc.archived_at is None
    for kind, data in (("snapshot", JPEG), ("clip", MP4)):
        m = env.repo.get_media(IID, kind)
        assert m is not None and Path(m.path).read_bytes() == data
    assert env.audits("archive removed") == []


def test_removed_incident_failed_unlink_stays_in_leftovers_and_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    archived = sorted(str(p) for p in _files(env.archive))
    env.advance(timedelta(days=731))
    _fail_unlink_under(monkeypatch, env.archive)
    result = env.mover.run_pass()
    assert result.removed == 1
    assert env.repo.get_incident(IID) is None
    assert env.repo.get_media(IID, "snapshot") is None
    (row,) = env.audits("archive removed")
    assert row["detail"]["incident_ids"] == [IID]
    # The rows are gone and audited; the files that could not be deleted are kept as leftovers.
    assert len(_files(env.archive)) == 2
    left = sorted(str(Path(p).resolve()) for _iid, p in env.repo.archived_with_source_left())
    assert left == sorted(str(Path(p).resolve()) for p in archived)
    monkeypatch.undo()
    env.mover.run_pass()
    assert _files(env.archive) == []
    assert env.repo.archived_with_source_left() == []
    assert [p for p in env.archive.rglob("*")] == []  # empty day folders pruned too


# --- a file missing at archive time does not block the return (Ruling F-3) -----------------


def test_reopen_of_incident_archived_without_snapshot_returns_cleanly(
    client: TestClient, app: FastAPI, hdr: Any, clock: FakeClock, settings: Any
) -> None:
    def put(kind: str, data: bytes, ctype: str) -> None:
        r = client.put(
            f"/api/v1/ingest/incidents/{IID}/{kind}",
            content=data,
            headers={**hdr(HSITE), "Content-Type": ctype},
        )
        assert r.status_code == 200

    body = _inc_json(verdict="REVIEW")
    assert client.put(f"/api/v1/ingest/incidents/{IID}", json=body, headers=hdr(HSITE)).is_success
    put("snapshot", JPEG, "image/jpeg")
    put("clip", MP4, "video/mp4")
    repo: Repository = app.state.repo
    mover: ArchiveMover = app.state.archive
    repo.apply_guard_action(
        IID,
        action="acknowledge",
        new_status="acknowledged",
        actor="op",
        note="",
        reason=None,
        seen_verdict=Verdict.REVIEW,
    )
    (Path(settings.media_dir) / HSITE / IID / "snapshot.jpg").unlink()  # lost before the move
    clock.advance(timedelta(hours=25).total_seconds())
    assert mover.run_pass().moved == 1
    # A late upsert raises the verdict: the incident is reopened and returns to the live queue.
    body = _inc_json(verdict="ALERT", seq=2)
    assert client.put(f"/api/v1/ingest/incidents/{IID}", json=body, headers=hdr(HSITE)).is_success
    result = mover.run_pass()
    assert result.failed == 0 and result.error is None
    assert mover.status().last_error is None  # no "Archive moves are failing" banner
    inc = repo.get_incident(IID)
    assert inc is not None and inc.status == "open" and inc.archived_at is None
    media_root = Path(settings.media_dir).resolve()
    for kind in ("snapshot", "clip"):
        m = repo.get_media(IID, kind)
        assert m is not None and Path(m.path).resolve().is_relative_to(media_root)
    assert mover.run_pass().failed == 0  # nothing left to return
    # The detail page lists a snapshot whose file is missing: its route says not found, and
    # the page shows "Snapshot unavailable"; the clip came back and is served.
    _login(client)
    assert client.get(f"/api/v1/incidents/{IID}").json()["has_snapshot"] is True
    assert client.get(f"/api/v1/incidents/{IID}/snapshot").status_code == 404
    clip = client.get(f"/api/v1/incidents/{IID}/clip")
    assert clip.status_code == 200 and clip.content == MP4


# --- Ruling F-4: loss is recorded at move time, never inferred at return time ----------------


def test_vanished_archive_volume_fails_the_return_and_keeps_archive_rows(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add(verdict="REVIEW")
    env.ack(verdict=Verdict.REVIEW)
    env.advance(timedelta(hours=13))
    assert env.mover.run_pass().moved == 1
    before = {k: env.repo.get_media(IID, k).path for k in ("snapshot", "clip")}  # type: ignore[union-attr]
    # A wrongly mounted or empty archive volume: the root is there and listable, files are not.
    shutil.rmtree(env.archive)
    env.archive.mkdir()
    kw = valid_incident_kwargs(incident_id=IID, site_id=SITE, verdict="ALERT", seq=2)
    env.repo.upsert_incident(IncidentUpsert(**kw), env.clock.now())
    result = env.mover.run_pass()
    assert result.failed >= 1 and result.error is not None
    assert env.mover.status().last_error is not None
    after = {k: env.repo.get_media(IID, k).path for k in ("snapshot", "clip")}  # type: ignore[union-attr]
    assert after == before  # still the archive paths: nothing is re-pointed to a guess
    for p in after.values():
        assert Path(p).resolve().is_relative_to(env.archive.resolve())


def test_row_left_on_live_path_is_removed_after_730_days(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.add()
    env.ack()
    env.advance(timedelta(hours=13))
    (env.media / SITE / IID / "snapshot.jpg").unlink()
    assert env.mover.run_pass().moved == 1
    assert env.repo.archived_with_source_left() == []  # the sweep has nothing to chase
    assert env.mover.run_pass().failed == 0
    env.advance(timedelta(days=731))
    result = env.mover.run_pass()
    assert (result.removed, result.failed) == (1, 0)
    assert env.repo.get_incident(IID) is None
    assert env.repo.get_media(IID, "snapshot") is None
    assert env.repo.archived_with_source_left() == []  # the live-path leftover was cleared
    assert _files(env.archive) == [] and _files(env.media) == []
    assert env.mover.status().last_error is None
