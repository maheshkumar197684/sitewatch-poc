# Incident Archive and Calendar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Handled incidents stay on the Alerts page in a "Recently handled" list for 12 or 24 hours, depending on the site's package. They then move, with their photo and clip, to an archive folder. The archive is browsed by a calendar with week, month and year views, offers evidence download, and is removed after 2 years.

**Architecture:**
- Records stay in `console.db`. New columns mark first receipt, handling, archiving and the site-local day.
- A background `ArchiveMover` in the console process moves files from `media/` to `archive/<site>/<yyyy>/<mm>/<dd>/<incident>/` and removes anything older than 730 days.
- New operator APIs and an `/archive` page serve the calendar and evidence zips.

**Tech Stack:** Python 3.12, FastAPI/Starlette, SQLite WAL, Jinja + vanilla JS (strict CSP), stdlib `zipfile`, pytest + Playwright e2e, ruff and pyright strict.

**Spec:** `docs/superpowers/specs/2026-12-24-incident-archive-design.md`

## Global Constraints

- Ages and windows use the console's real receive time (`first_received_at`), never `started_at`, which may be on a demo clock.
- Calendar days and archive folder dates are the site-local date (`sites.yaml` `timezone`) of `first_received_at`. They are stored once as `local_day` (`YYYY-MM-DD`) and never change.
- Live windows are **12 or 24 hours only**. Package defaults: `alert` = 12, `pro` = 24, `guarded` = 24. A site with neither `package` nor `live_window_hours` gets 24.
- Retention is `RETENTION_DAYS = 730`, measured from `first_received_at`. Audit rows older than 730 days are removed too.
- An incident is archived only when its status is `acknowledged`, `false_alarm` or `auto_closed` and `handled_at + window` is in the past. `open` and `escalated` incidents are never archived.
- Nothing is deleted on a failed copy. The order is: copy (temp name, fsync, rename) → verify size → one DB transaction → delete source.
- Audit action strings, exact:
  - `archive moved` (actor `system`)
  - `archive removed` (actor `system`)
  - `archive returned` (actor `system:<site_id>`)
  - `archive viewed` (actor = signed-in account)
  - `evidence downloaded` (actor = signed-in account)
- The archive is view-only. Archived incidents accept no guard actions; the API returns 409 and the UI shows no buttons.
- Media and zips are served only to a signed-in session, with `Cache-Control: private, no-store`. Paths are built from validated ids only (`validate_incident_id`) and must resolve inside `media_dir` or `archive_dir`.
- Both looks (Navy frame, Control room), IBM Plex, US 12-hour times via `timefmt` / `Wardline.time.*`, AA text contrast and 3:1 for UI parts, US English.
- Standard library only for new code (`zipfile`). No new dependencies.
- A soak test is running until about 21:44 on 2026-12-24:
  - no docker or compose commands;
  - use `uv run --no-sync` only;
  - run tests with `-m "not stack"`;
  - do not touch `C:\cctv-data` or ports 8080, 8971, 2586 and 8090.

## Review Focus

1. **DST and midnight edges.** An incident received at 1:30 AM on a DST change day, or at 11:59 PM site time, lands on the correct site-local day. → Task A1 test `test_local_day_uses_site_timezone_across_dst`.
2. **Crash mid-move.** The copy is done but the DB is not updated, or the DB is updated but the source is not deleted. The next pass finishes the work and nothing is lost or duplicated. → Task A2 tests `test_pass_recovers_after_copy_without_db_update` and `test_pass_deletes_leftover_source_after_db_update`.
3. **Window changed by staff.** `live_window_hours` changes from 24 to 12, and on the next pass incidents handled 13 hours ago move. → Task A2 test `test_window_change_applies_on_next_pass`.
4. **Site removed from `sites.yaml`.** Its incidents use the 24-hour default and still archive and purge. → Task A2 test `test_unknown_site_uses_default_window`.
5. **Incident with no media.** It archives and purges without errors, and its evidence zip has only the details files. → Task A2 test `test_incident_without_media_archives` and Task A5 test `test_evidence_zip_without_media`.

---

### Task A1: Data model, site window settings and compose mount

**Files:**
- Modify: `src/sitewatch/console/settings.py`: `SiteRecord`, `load_sites`, and `ConsoleSettings.archive_dir`.
- Modify: `src/sitewatch/console/db.py`: schema, `_MIGRATIONS`, `StoredIncident`, insert and update paths, and `apply_guard_action`.
- Modify: `src/sitewatch/console/operator_api.py`: `/api/v1/sites` adds `live_window_hours`, `package` and `window_error`.
- Modify: `docker-compose.yml:209-210`: add `- ${SITEWATCH_DATA_DIR}/archive:/data/archive`.
- Modify: `config/console/sites.example.yaml`: show `package:` on each site (warehouse-a `pro`, construction-b `alert`, retail-c `pro`, care-d `guarded`), plus a comment about `live_window_hours`.
- Test: `tests/console/test_archive_model.py`.

**Interfaces:**
- Produces, in `settings.py`:
  - `PACKAGE_WINDOWS: dict[str, int] = {"alert": 12, "pro": 24, "guarded": 24}`
  - `DEFAULT_WINDOW_HOURS = 24`
  - `RETENTION_DAYS = 730`
  - `SiteRecord` gains `package: str | None = None`, `live_window_hours: int = 24` (the effective value) and `window_error: str | None = None`.
  - `ConsoleSettings.archive_dir -> Path` (`data_dir / "archive"`).
- Produces, in `db.py`:
  - New incident columns: `first_received_at TEXT`, `handled_at TEXT`, `archived_at TEXT`, `local_day TEXT`.
  - Index `idx_incidents_archive ON incidents(archived_at, handled_at)` and index `idx_incidents_day ON incidents(local_day, site_id)`.
  - `StoredIncident` gains `first_received_at: datetime`, `handled_at: datetime | None`, `archived_at: datetime | None` and `local_day: str`.
  - `Repository.__init__` gains `site_timezones: Mapping[str, str] | None = None`. It is used to compute `local_day`. An unknown site falls back to UTC.

- [ ] **Step 1: Write failing tests.**
  - `test_package_sets_window`: `package: alert` gives 12, `pro` gives 24, `guarded` gives 24, and no fields give 24.
  - `test_live_window_overrides_package`: `package: pro` with `live_window_hours: 12` gives 12.
  - `test_invalid_window_is_reported`: `live_window_hours: 6` gives 24 if the package is `pro` (the package default), and `window_error == "live_window_hours must be 12 or 24"`. An unknown package `gold` gives 24 with `window_error == "unknown package 'gold'"`.
  - `test_first_received_at_set_once`: insert, then a later upsert. `first_received_at` keeps the insert time while `received_at` advances.
  - `test_local_day_uses_site_timezone_across_dst`: site `America/Chicago`. Received `2027-03-14T07:30:00Z` gives `local_day == "2027-03-14"`. Received `2027-03-15T04:59:00Z` gives `"2027-03-14"`.
  - `test_handled_at_set_by_acknowledge_and_false_alarm_not_escalate`.
  - `test_handled_at_set_when_inserted_auto_closed`.
  - `test_reopen_clears_handled_at`: an acknowledged incident gets a raised verdict, then `status == "open"` and `handled_at is None`.
  - `test_migration_backfills_existing_rows`: an old-schema DB with rows gets `first_received_at = received_at`, `local_day` computed, and `handled_at = updated_at` for final statuses.
  - `test_sites_api_reports_window`: `/api/v1/sites` items include `live_window_hours`, `package` and `window_error`.
- [ ] **Step 2: Run and confirm they fail.** Run `uv run --no-sync pytest tests/console/test_archive_model.py -m "not stack" -q`. They should FAIL.
- [ ] **Step 3: Implement.** Follow the existing `_MIGRATIONS` pattern for the columns. Add a one-off backfill in `Repository.__init__` that runs only where `first_received_at IS NULL`. Pass `site_timezones` from `create_app` using `{s.site_id: s.timezone for s in sites}`.
- [ ] **Step 4: Run the tests until they pass.** Also run the whole `tests/console -m "not stack"` suite; it should still pass.
- [ ] **Step 5: Commit.** Message: `archive: data model, site windows, compose mount`.

### Task A2: Archive mover, late updates and media paths

**Files:**
- Create: `src/sitewatch/console/archive.py`.
- Modify: `src/sitewatch/console/db.py`: new repository methods, plus un-archiving in `_update_incident_locked`.
- Modify: `src/sitewatch/console/ingest.py`: late media for an archived incident is written into its archive folder.
- Modify: `src/sitewatch/console/media.py`: `store_media` accepts a target root.
- Modify: `src/sitewatch/console/operator_api.py:184-199`: `media_response` accepts paths under `media_dir` or `archive_dir`.
- Modify: `src/sitewatch/console/app.py`: build the mover, start and stop it in `lifespan`, set `app.state.archive`.
- Test: `tests/console/test_archive_mover.py`.

**Interfaces:**
- Consumes the A1 columns and the `SiteRecord.live_window_hours` values.
- Produces, in `archive.py`:
  - `archive_path(archive_dir: Path, site_id: str, local_day: str, incident_id: str) -> Path`. Returns `archive_dir/site/yyyy/mm/dd/incident`, validated to stay inside `archive_dir`.
  - `@dataclass(frozen=True) class PassResult: moved: int; removed: int; failed: int; error: str | None`
  - `@dataclass(frozen=True) class ArchiveStatus: last_pass_at: datetime | None; last_error: str | None; bytes_used: int`
  - `class ArchiveMover(repo: Repository, media_dir: Path, archive_dir: Path, clock: Clock, windows: Mapping[str, int], interval_s: float = 300.0)` with:
    - `run_pass() -> PassResult`, which is synchronous and serialised by an internal lock;
    - `async start() -> None` and `async stop() -> None`, where start runs one pass and then every `interval_s`;
    - `status() -> ArchiveStatus`.
- Produces, in `db.py`:
  - `due_for_archive(now: datetime, windows: Mapping[str, int], default_hours: int, limit: int = 200) -> list[StoredIncident]`
  - `mark_archived(incident_id: str, paths: Mapping[str, str], at: datetime) -> bool`
  - `archived_with_source_left(limit: int = 200) -> list[tuple[str, str]]`, which returns `(incident_id, stale_source_path)` pairs left by a crash
  - `due_for_removal(cutoff: datetime, limit: int = 200) -> list[StoredIncident]`
  - `remove_incidents(incident_ids: Collection[str], at: datetime) -> int`, which deletes `incident_media`, `pushes` and `incidents` rows
  - `purge_audit(cutoff: datetime) -> int`
  - `unarchive_locked(...)`, used inside `_update_incident_locked`

- [ ] **Step 1: Write failing tests.** Use a fake clock and `tmp_path`.
  - `test_moves_handled_incident_after_window`: handled at T. At T+11h59m (window 12) nothing moves. At T+12h01m the files are at `archive_path(...)`, `media/` no longer holds them, `get_media(...).path` points into the archive, `archived_at` is set, and one `archive moved` audit row exists.
  - `test_open_and_escalated_never_move`: received 3 days ago, still `open` or `escalated`, so nothing moves.
  - `test_pass_recovers_after_copy_without_db_update`: copy present, DB unchanged. The next pass completes, with a single file in the archive and none in `media/`.
  - `test_pass_deletes_leftover_source_after_db_update`.
  - `test_failed_copy_keeps_incident_live`: make the archive dir read-only, or monkeypatch the copy to raise `OSError("disk full")`. Then `PassResult.failed == 1`, the source is intact, `archived_at is None`, and `status().last_error` contains `"disk full"`. A later successful pass clears `last_error`.
  - `test_window_change_applies_on_next_pass`.
  - `test_unknown_site_uses_default_window`.
  - `test_incident_without_media_archives`.
  - `test_removes_after_730_days`: `first_received_at` 731 days ago gives files and rows gone, empty day folders gone, and one `archive removed` row. An incident 729 days old is kept. An audit row 731 days old is removed.
  - `test_late_raise_returns_incident_to_live`: archived and acknowledged, then an upsert raises the verdict. Result: `status == "open"`, `archived_at is None`, files are back in `media/`, and an `archive returned` row exists.
  - `test_late_media_for_archived_incident_goes_to_archive`: `PUT` clip for an archived incident gives a file under its archive folder.
  - `test_media_route_serves_archived_file` and `test_media_route_rejects_path_outside_roots`.
  - `test_bytes_used_counts_archive`.
- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --no-sync pytest tests/console/test_archive_mover.py -m "not stack" -q`.
- [ ] **Step 3: Implement.**
  - Copy using `shutil.copyfile` to `<name>.tmp`, then `os.fsync`, then `os.replace`.
  - Un-archiving on a reopen happens in the same transaction as the upsert. File moves back to `media/` are queued and done right after commit, with the same copy, verify, delete order.
  - Log failures without secrets. Use `repr` of the exception class and message only.
- [ ] **Step 4: Run until they pass.** Then run the full `tests/console -m "not stack"`, ruff and pyright.
- [ ] **Step 5: Commit.** Message: `archive: background mover, 2-year removal, late updates`.

### Task A3: Alerts page — "Recently handled" list and per-site window

**Files:**
- Modify: `src/sitewatch/console/operator_api.py`:
  - `GET /api/v1/incidents` excludes archived incidents.
  - New `GET /api/v1/handled`.
  - Header counts use each site's window.
  - Actions on an archived incident return 409 `{"detail": "incident is archived"}`.
- Modify: `src/sitewatch/console/templates/console.html` and `src/sitewatch/console/static/js/console.js`:
  - add a "Recently handled" list;
  - remove the 12-hour `since` filter from Escalated;
  - when the selected incident moves, show "Moved to the Archive" with a link.
- Modify: `src/sitewatch/console/static/css/app.css`, for list styles that reuse the existing tokens.
- Test: `tests/console/test_handled_api.py` and `tests/e2e/test_handled_e2e.py`.

**Interfaces:**
- `GET /api/v1/handled?limit=100` returns `{"items": [{"incident_id", "site_id", "site_name", "camera", "verdict", "status", "reason", "handled_at", "handled_by", "description"}]}`.
  - Newest `handled_at` first.
  - Only `acknowledged` and `false_alarm` incidents, not archived.
  - `handled_by` and `reason` come from the latest guard-action audit row.
- `GET /api/v1/incidents/{id}` adds `"archived": bool` and `"local_day": str`.

- [ ] **Step 1: Write failing tests.**
  - `test_handled_lists_acknowledged_and_false_alarm_newest_first`.
  - `test_handled_excludes_auto_closed_and_archived`.
  - `test_incidents_list_excludes_archived`.
  - `test_action_on_archived_incident_is_409`.
  - `test_escalated_older_than_12h_still_listed`.
  - e2e `test_recently_handled_shows_after_acknowledge`: acknowledge an incident. The row appears under "Recently handled" with "Acknowledged" and the account, and the detail opened from it has no action buttons.
- [ ] **Step 2: Run them and confirm they fail.** Run `uv run --no-sync pytest tests/console/test_handled_api.py tests/e2e/test_handled_e2e.py -m "not stack" -q`.
- [ ] **Step 3: Implement.** Copy: the list heading is "Recently handled". Its empty state reads "Nothing handled in this window."
- [ ] **Step 4: Run them until they pass.** Then run the whole `-m "not stack"` suite.
- [ ] **Step 5: Commit.** Message: `alerts: Recently handled list, per-site window`.

### Task A4: Archive page and calendar

**Files:**
- Create: `src/sitewatch/console/templates/archive.html`, `src/sitewatch/console/static/js/archive.js`.
- Modify: `src/sitewatch/console/web.py`: add `GET /archive`.
- Modify: `src/sitewatch/console/templates/base.html`: add an "Archive" nav item after "Audit".
- Modify: `src/sitewatch/console/operator_api.py`: add the archive APIs.
- Modify: `src/sitewatch/console/static/css/app.css`.
- Test: `tests/console/test_archive_api.py`, `tests/e2e/test_archive_e2e.py`.

**Interfaces:**
- `GET /api/v1/archive/days?from=YYYY-MM-DD&to=YYYY-MM-DD&site=<id>` returns `{"days": [{"day", "alert", "review", "dismissed"}]}`.
  - Only archived incidents are included.
  - `from` is clamped to today minus 730 days. A range over 366 days returns 422.
- `GET /api/v1/archive/day/YYYY-MM-DD?site=<id>&dismissed=0|1` returns `{"items": [...]}`, using the same item shape as `/handled`, ordered by time. Dismissed incidents are included only when `dismissed=1`.
- `GET /api/v1/archive/status` returns `{"bytes_used", "last_error", "last_pass_at", "oldest_day", "today"}`.
- Opening an archived incident through `GET /api/v1/incidents/{id}` writes one `archive viewed` audit row per request.

- [ ] **Step 1: Write failing tests.**
  - `test_days_counts_by_verdict_and_site`.
  - `test_days_range_clamped_and_capped`.
  - `test_day_list_hides_dismissed_by_default`.
  - `test_viewing_archived_incident_is_audited`.
  - `test_status_reports_error_and_bytes`.
  - `test_archive_apis_require_session`: each returns 401 or a redirect without a session.
  - `test_bad_day_format_is_422`.
  - e2e `test_archive_month_week_year_views`, run in both looks:
    - Month is the default.
    - Clicking a day with a badge lists its incidents.
    - Week and Year switch views.
    - Navigation stops at the oldest kept day and at today.
    - The opened detail shows the photo and has no action buttons.
  - e2e `test_archive_failure_banner`: a status `last_error` shows the "Archive moves are failing:" banner.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement the page.**
  - Calendar headings use US formats: "December 2026", "Tue, Dec 2".
  - Badge text is ALERT and REVIEW counts with text labels, not color alone.
  - In the Year view, days are shaded from the existing tokens.
  - "Space used" shows a US-format size, such as "1.2 GB".
- [ ] **Step 4: Run them until they pass.** Then run the whole `-m "not stack"` suite.
- [ ] **Step 5: Commit.** Message: `archive: calendar page with week, month and year views`.

### Task A5: Evidence download

**Files:**
- Create: `src/sitewatch/console/evidence.py`.
- Modify: `src/sitewatch/console/operator_api.py`: add `GET /api/v1/incidents/{id}/evidence.zip`.
- Modify: `console.js` and `archive.js`: add a "Download evidence" button on the live and archived detail.
- Test: `tests/console/test_evidence.py`.

**Interfaces:**
- `build_evidence_zip(incident: StoredIncident, site_name: str, timezone: str, history: list[dict[str, Any]], snapshot: Path | None, clip: Path | None) -> bytes`
- `evidence_filename(incident: StoredIncident, timezone: str) -> str`, which returns `wardline-<site_id>-<yyyymmdd-hhmm>-<first 8 of id>.zip` (site-local time).

- [ ] **Step 1: Write failing tests.**
  - `test_evidence_zip_contents`: the zip contains exactly `snapshot.jpg`, `clip.mp4`, `details.txt` and `details.json`. `details.txt` contains the incident id, site name, camera, a local time with zone abbreviation (for example `10:42 PM CST`), the verdict, status and every history row.
  - `test_evidence_zip_without_media`: the zip contains only `details.txt` and `details.json`.
  - `test_evidence_download_is_audited`: one `evidence downloaded` row, with actor = the account.
  - `test_evidence_headers`: `Content-Disposition: attachment; filename="wardline-..."` and `Cache-Control: private, no-store`.
  - `test_evidence_requires_session`.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement.** Build the zip in memory with `zipfile.ZIP_DEFLATED` for the text files and `ZIP_STORED` for jpg and mp4. Times use `timefmt`.
- [ ] **Step 4: Run them until they pass.** Then run the whole `-m "not stack"` suite.
- [ ] **Step 5: Commit.** Message: `archive: evidence download`.

### Task A6: Next phase mockup — package and console window

**Files:**
- Modify: the Sites tab of the Next phase mockup (`src/sitewatch/console/static/js/` mockup script and `next_phase.html`).
- Modify: `src/sitewatch/console/setup_mockup.py`, which seeds `package` and `live_window_hours` from `SiteRecord`.
- Test: extend the existing mockup e2e test file. Find it with `grep -l next-phase tests/e2e`.

- [ ] **Step 1: Write a failing e2e test.** `test_mockup_site_package_and_window`:
  - the site form has a "Package" select (Alert, Pro, Guarded) and a "Console window" select (12 hours, 24 hours);
  - choosing Alert sets the window to 12 hours;
  - the window can be changed by hand;
  - nothing is saved after a reload;
  - the mockup banner stays visible.
- [ ] **Step 2: Run it and confirm it fails.**
- [ ] **Step 3: Implement the change.**
- [ ] **Step 4: Run it until it passes.**
- [ ] **Step 5: Commit.** Message: `mockup: package and console window per site`.

### Task A7: Documents and screenshots

**Files:**
- Modify: `docs/wardline/brand.yaml` and `docs/wardline/content/*.yaml`. Replace the "No automatic expiry in this release…" statement (Ruling D2-5) everywhere with this lifecycle: "Handled incidents stay in the console for 12 or 24 hours, depending on the package, then move to the archive. The archive keeps them for 2 years, then removes them."
  - Package tables: Alert "12-hour console window", Pro and Guarded "24-hour console window", "adjustable by Wardline".
- Modify: `docs/wardline/content/user-guide.yaml`. Add a "Recently handled" section on the Alerts page. Add a new chapter, "Find past incidents in the Archive", covering the calendar views, opening an incident and "Download evidence".
- Modify: `docs/wardline/content/admin-install-guide.yaml`. Cover:
  - the `package` and `live_window_hours` fields, with valid values;
  - the archive folder `${SITEWATCH_DATA_DIR}/archive`;
  - backups must include `archive/`;
  - disk planning: "watch Space used on the Archive page" (no figures).
- Capture new screenshots with `tests/e2e/capture_screens`, using the clean seed with archived incidents seeded through the repository: `archive-month-navy`, `archive-month-control-room`, `archive-day-navy` and `alerts-recently-handled-navy`. Add them to the screenshot-use rules.
- Test: extend `tests/docs/test_guides.py` and `tests/docs/test_catalogues.py`.

- [ ] **Step 1: Write failing tests.**
  - `test_no_document_says_no_automatic_expiry`.
  - `test_lifecycle_sentence_in_every_document`.
  - `test_user_guide_has_archive_chapter`.
  - `test_admin_guide_documents_window_fields_and_archive_backup`.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Edit the content and capture the screenshots.** Use free ports only; never 8080, 8971, 2586 or 8090.
- [ ] **Step 4: Build and check.**
  1. Run `uv run --no-sync python -m sitewatch.docs.build`. It must exit 0.
  2. Render the changed pages to the scratchpad and look at them.
  3. Run the full `-m "not stack"` suite, ruff and pyright.
- [ ] **Step 5: Commit.** Message: `docs: archive lifecycle, Archive chapter, admin window fields`.

### Task A8 (after the soak ends): Stack check

- [ ] **Step 1:** Run `docker compose --profile demo up -d --build`. Confirm the console container has `/data/archive` mounted to `${SITEWATCH_DATA_DIR}/archive`.
- [ ] **Step 2:** Set a site's `live_window_hours: 12` and acknowledge an incident. Temporarily inject time through the test clock path (not the system clock), then run one `ArchiveMover.run_pass()` through a small `uv run python -c` script against the stack DB copy. Confirm the files land under `archive/<site>/<yyyy>/<mm>/<dd>/`.
- [ ] **Step 3:** Recreate the console container. The archive files and the calendar entry must survive.
- [ ] **Step 4:** Record the result in `docs/demo-runbook.md` and commit. Message: `runbook: archive stack check`.
