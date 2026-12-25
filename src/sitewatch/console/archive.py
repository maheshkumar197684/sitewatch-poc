"""Incident archive mover (A2): live window -> archive folder -> removal after 2 years.

A background task in the console process. Each pass:

1. finishes returns: live incidents whose media still sits in the archive (a late upsert
   reopened them) get their files copied back to media/;
2. deletes leftover files the DB no longer references (a crash between commit and delete);
3. moves handled incidents whose window has passed: copy (temp name, fsync, rename), verify
   size, one DB transaction (media paths + archived_at), then delete the source;
   a file missing from a readable incident folder does not block the move: the incident is
   archived and that file is reported missing (a gone or unreadable folder fails the move);
4. removes archived incidents first received more than RETENTION_DAYS ago, their files and
   empty day folders, and audit rows older than RETENTION_DAYS.

Nothing is deleted on a failed copy; a failed incident stays live and is retried next pass.
Files are only ever deleted inside media_dir or archive_dir.
"""

import asyncio
import contextlib
import logging
import os
import re
import shutil
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from sitewatch.clock import Clock
from sitewatch.console.db import Repository, StoredIncident
from sitewatch.console.media import store_media
from sitewatch.console.settings import DEFAULT_WINDOW_HOURS, RETENTION_DAYS
from sitewatch.contracts import is_valid_incident_id

logger = logging.getLogger(__name__)

_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def archive_path(archive_dir: Path, site_id: str, local_day: str, incident_id: str) -> Path:
    """archive_dir/<site>/<yyyy>/<mm>/<dd>/<incident>, resolved; ValueError for any part that
    is not a validated id or YYYY-MM-DD date, or a result outside archive_dir."""
    if not is_valid_incident_id(site_id) or not is_valid_incident_id(incident_id):
        raise ValueError("invalid archive id")
    if not _DAY_RE.fullmatch(local_day):
        raise ValueError("invalid archive day")
    date.fromisoformat(local_day)  # a real date, or ValueError
    yyyy, mm, dd = local_day.split("-")
    root = archive_dir.resolve()
    path = (root / site_id / yyyy / mm / dd / incident_id).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("invalid archive path")
    return path


@dataclass(frozen=True)
class PassResult:
    moved: int
    removed: int
    failed: int
    error: str | None


@dataclass(frozen=True)
class ArchiveStatus:
    last_pass_at: datetime | None
    last_error: str | None
    bytes_used: int


def describe_error(exc: BaseException) -> str:
    """Exception class and message only: for an OSError the strerror, never the filename (paths
    can contain secrets such as a data-dir layout)."""
    if isinstance(exc, OSError) and exc.strerror:
        msg = exc.strerror
    else:
        msg = str(exc.args[0]) if exc.args else ""
    return f"{type(exc).__name__}({msg!r})"


def _copy_verified(src: Path, dst: Path) -> None:
    """Copy to <name>.tmp, fsync, rename over dst, then check the size matches the source."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        shutil.copyfile(src, tmp)
        with open(tmp, "rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise
    if dst.stat().st_size != src.stat().st_size:
        with contextlib.suppress(OSError):
            dst.unlink()
        raise OSError("size mismatch after copy")


def _tree_size(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(dirpath, name))
    return total


class ArchiveMover:
    def __init__(
        self,
        repo: Repository,
        media_dir: Path,
        archive_dir: Path,
        clock: Clock,
        windows: Mapping[str, int],
        interval_s: float = 300.0,
        batch: int = 200,
    ) -> None:
        """`windows` (site_id -> live window hours) is read on every pass, so a changed mapping
        applies on the next one; a site missing from it gets DEFAULT_WINDOW_HOURS."""
        self._repo = repo
        self._media_dir = media_dir.resolve()
        self._archive_dir = archive_dir.resolve()
        self._clock = clock
        self._windows = windows
        self._interval_s = interval_s
        self._batch = batch
        self._pass_lock = threading.Lock()  # one pass at a time
        # Held for one incident's file work (move, return, removal, late media store), so ingest
        # never waits for a whole pass, and never writes into a folder mid-move.
        self._file_lock = threading.Lock()
        self._last_pass_at: datetime | None = None
        self._last_error: str | None = None
        self._bytes_used = 0
        self._task: asyncio.Task[None] | None = None
        repo.set_return_listener(self.return_to_live)

    # --- status ---------------------------------------------------------------------
    def status(self) -> ArchiveStatus:
        return ArchiveStatus(self._last_pass_at, self._last_error, self._bytes_used)

    # --- background task ------------------------------------------------------------
    async def start(self) -> None:
        """Run one pass now (in the background) and then every interval_s."""
        if self._task is None:
            self._task = asyncio.create_task(self._run_forever())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(self._wait_idle)  # a pass already in its thread finishes

    def _wait_idle(self) -> None:
        with self._pass_lock:
            pass

    async def _run_forever(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.run_pass)
            except Exception as exc:  # never let the loop die
                logger.warning("archive pass crashed: %s", describe_error(exc))
            await asyncio.sleep(self._interval_s)

    # --- one pass -------------------------------------------------------------------
    def run_pass(self) -> PassResult:
        with self._pass_lock:
            now = self._clock.now()
            errors: list[str] = []
            failed = moved = removed = 0
            try:
                failed += self._finish_returns(errors)
                failed += self._delete_leftovers(errors)
                moved, f = self._move_due(now, errors)
                failed += f
                removed, f = self._remove_old(now, errors)
                failed += f
            except Exception as exc:  # a DB error: report it, retry next pass
                failed += 1
                errors.append(describe_error(exc))
                logger.warning("archive pass failed: %s", errors[-1])
            self._bytes_used = _tree_size(self._archive_dir)
            error = errors[0] if errors else None
            self._last_pass_at, self._last_error = now, error
            return PassResult(moved=moved, removed=removed, failed=failed, error=error)

    def _move_due(self, now: datetime, errors: list[str]) -> tuple[int, int]:
        due = self._repo.due_for_archive(now, self._windows, DEFAULT_WINDOW_HOURS, self._batch)
        moved: list[str] = []
        failed = 0
        for inc in due:
            try:
                with self._file_lock:
                    ok = self._move_one(inc, now)
            except Exception as exc:
                failed += 1
                errors.append(describe_error(exc))
                logger.warning("archive move failed for %s: %s", inc.incident_id, errors[-1])
                continue
            if ok:
                moved.append(inc.incident_id)
        if moved:
            detail = {"count": len(moved), "incident_ids": moved}
            self._repo.add_audit("system", "archive moved", None, detail, now)
        return len(moved), failed

    def _move_one(self, inc: StoredIncident, now: datetime) -> bool:
        folder = archive_path(self._archive_dir, inc.site_id, inc.local_day, inc.incident_id)
        media = self._repo.list_media(inc.incident_id)
        paths: dict[str, str] = {}
        for m in media:
            src = Path(m.path).resolve()
            dst = folder / src.name
            if src != dst:
                if not src.exists() and dst.is_file() and dst.stat().st_size == m.bytes:
                    pass  # copied earlier and the source is already gone: keep the copy
                else:
                    if not self._inside_roots(src):
                        raise OSError("media path outside the media folders")
                    if self._source_missing(src):
                        # One lost file must not block the incident (or keep the failure banner
                        # up) forever: archive it, with its row pointing at the expected archive
                        # path, so the detail page and the evidence sheet report it as missing.
                        logger.warning(
                            "archive move for %s: its %s file is missing; archived without it",
                            inc.incident_id,
                            m.kind,
                        )
                    else:
                        _copy_verified(src, dst)
            paths[m.kind] = str(dst)
        if not self._repo.mark_archived(inc.incident_id, paths, now, handled_at=inc.handled_at):
            # Reopened or handled again meanwhile: drop the unreferenced copies, stay live.
            for p in paths.values():
                self._delete_if_unreferenced(Path(p))
            return False
        # Committed: the move counts. Deleting the source is best effort; its leftover row
        # (written by mark_archived) makes the next pass retry it.
        for m in media:
            if Path(m.path).resolve() != folder / Path(m.path).name:
                try:
                    self._delete_leftover(inc.incident_id, m.path)
                except Exception as exc:
                    logger.warning(
                        "archive source delete failed for %s (retried next pass): %s",
                        inc.incident_id,
                        describe_error(exc),
                    )
        return True

    def _remove_old(self, now: datetime, errors: list[str]) -> tuple[int, int]:
        """Ruling F-2: the database decides first. Under the file lock, one transaction
        re-checks that each incident is still due, records its media paths as leftovers,
        deletes its rows and writes the audit row; only then are the files of the incidents it
        removed deleted. A reopen mid-pass keeps rows and files; a failed unlink stays a
        leftover and is retried (Ruling A2-1)."""
        cutoff = now - timedelta(days=RETENTION_DAYS)
        self._repo.purge_audit(cutoff)
        due = self._repo.due_for_removal(cutoff, self._batch)
        if not due:
            return 0, 0
        with self._file_lock:
            removed = set(self._repo.remove_incidents([i.incident_id for i in due], now, cutoff))
        failed = 0
        for inc in due:
            if inc.incident_id not in removed:
                continue
            try:
                with self._file_lock:
                    self._remove_files(inc)
            except Exception as exc:
                failed += 1
                errors.append(describe_error(exc))
                logger.warning("archive removal failed for %s: %s", inc.incident_id, errors[-1])
        return len(removed), failed

    def _remove_files(self, inc: StoredIncident) -> None:
        """Delete a removed incident's files: every leftover recorded for it (its media, and
        stale files from an earlier failed delete), then its archive folder. A row is cleared
        only when its file is gone; a failed one stays and later passes retry it."""
        folder = archive_path(self._archive_dir, inc.site_id, inc.local_day, inc.incident_id)
        all_gone = True
        for path in self._repo.leftovers_for(inc.incident_id):
            try:
                self._delete_leftover(inc.incident_id, path)
            except Exception as exc:
                all_gone = False
                logger.warning(
                    "archive leftover delete failed for %s (retried next pass): %s",
                    inc.incident_id,
                    describe_error(exc),
                )
        if not all_gone:
            return  # keep the folder; the leftover sweep deletes the files and prunes it
        if folder.exists():
            shutil.rmtree(folder)  # stray files such as a .tmp from an interrupted copy
        self._prune(folder.parent)

    # --- returns to the live queue -------------------------------------------------------
    def return_to_live(self, incident_ids: list[str]) -> None:
        """Return listener: a late upsert reopened these archived incidents (archived_at is
        already cleared). Copy their files back to media/; a failure is retried next pass."""
        for iid in incident_ids:
            try:
                with self._file_lock:
                    self._return_one(iid)
            except Exception as exc:
                logger.warning("archive return failed for %s: %s", iid, describe_error(exc))

    def _finish_returns(self, errors: list[str]) -> int:
        failed = 0
        prefix = str(self._archive_dir) + os.sep
        for iid in self._repo.live_with_archived_media(prefix, self._batch):
            try:
                with self._file_lock:
                    self._return_one(iid)
            except Exception as exc:
                failed += 1
                errors.append(describe_error(exc))
                logger.warning("archive return failed for %s: %s", iid, errors[-1])
        return failed

    def _return_one(self, incident_id: str) -> None:
        inc = self._repo.get_incident(incident_id)
        if inc is None or inc.archived_at is not None:
            return
        for m in self._repo.list_media(incident_id):
            src = Path(m.path).resolve()
            if not src.is_relative_to(self._archive_dir):
                continue
            dst = (self._media_dir / inc.site_id / incident_id / src.name).resolve()
            if not dst.is_relative_to(self._media_dir):
                raise OSError("invalid media path")
            if self._archived_file_missing(src):
                # Archived without this file (it was already missing at the move, Ruling F-3):
                # point the row back at the live location, still missing, so the return finishes.
                logger.warning(
                    "archive return for %s: its %s file is missing; returned without it",
                    incident_id,
                    m.kind,
                )
            else:
                _copy_verified(src, dst)
            if self._repo.set_media_path(incident_id, m.kind, m.path, str(dst)):
                self._delete_leftover(incident_id, m.path)
            else:
                self._delete_if_unreferenced(dst)

    # --- late media ------------------------------------------------------------------------
    def store_incident_media(
        self, site_id: str, incident_id: str, kind: str, filename: str, data: bytes
    ) -> Path | None:
        """Store an uploaded snapshot or clip: into the archive folder if the incident is
        archived, else media/. Returns the path, or None if another site owns the incident."""
        with self._file_lock:
            inc = self._repo.get_incident(incident_id)
            if inc is not None and inc.archived_at is not None:
                folder = archive_path(self._archive_dir, site_id, inc.local_day, incident_id)
                path = store_media(
                    self._archive_dir, site_id, incident_id, filename, data, target_dir=folder
                )
            else:
                path = store_media(self._media_dir, site_id, incident_id, filename, data)
            old = self._repo.get_media(incident_id, kind)
            if not self._repo.save_media(incident_id, site_id, kind, str(path), len(data)):
                return None
            if old is not None and Path(old.path).resolve() != path.resolve():
                self._delete_if_unreferenced(Path(old.path))
            return path

    # --- files -------------------------------------------------------------------------
    def _inside_roots(self, path: Path) -> bool:
        p = path.resolve()
        return any(
            p.is_relative_to(root) and p != root for root in (self._media_dir, self._archive_dir)
        )

    @staticmethod
    def _source_missing(src: Path) -> bool:
        """True when the file alone is missing from a readable incident folder. Raises when the
        folder itself is gone or unreadable (an unmounted volume, a permission problem): that
        fails the move, which is retried next pass."""
        folder = src.parent
        if not folder.is_dir():
            raise OSError("incident media folder is missing")
        names = os.listdir(folder)  # PermissionError (an OSError) if unreadable
        return src.name not in names

    def _archived_file_missing(self, src: Path) -> bool:
        """For a return: True when the archive file alone is missing. Its incident folder may
        already be gone (pruned once its other files went back), so then the archive root must
        be readable; an unreadable folder or root raises, failing the return for a retry."""
        folder = src.parent
        if folder.is_dir():
            return src.name not in os.listdir(folder)
        os.listdir(self._archive_dir)  # unmounted or unreadable: OSError
        return True

    def _delete_leftovers(self, errors: list[str]) -> int:
        failed = 0
        for iid, path in self._repo.archived_with_source_left(self._batch):
            try:
                with self._file_lock:
                    self._delete_leftover(iid, path)
            except Exception as exc:
                failed += 1
                errors.append(describe_error(exc))
                logger.warning("archive leftover delete failed for %s: %s", iid, errors[-1])
        return failed

    def _delete_leftover(self, incident_id: str, path: str) -> None:
        """Delete a file the DB no longer references, then forget it. Never deletes a file
        that is referenced again or lies outside media_dir and archive_dir."""
        p = Path(path)
        if not self._repo.is_media_path_referenced(path) and self._inside_roots(p):
            p.unlink(missing_ok=True)
            self._prune(p.resolve().parent)
        self._repo.clear_leftover(incident_id, path)

    def _delete_if_unreferenced(self, path: Path) -> None:
        if not self._repo.is_media_path_referenced(str(path)) and self._inside_roots(path):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            self._prune(path.resolve().parent)

    def _prune(self, folder: Path) -> None:
        """Remove empty folders from `folder` up to (not including) its media or archive root."""
        folder = folder.resolve()
        for root in (self._media_dir, self._archive_dir):
            if not folder.is_relative_to(root):
                continue
            while folder != root and folder.is_relative_to(root):
                try:
                    folder.rmdir()
                except OSError:
                    return
                folder = folder.parent
            return
