# Incident archive and calendar: design

Status: the owner chose approach A and the "Recently handled" list. The design is awaiting approval.
Date: 2026-12-24.

## Intent

Today the console never deletes anything. Every incident, snapshot and clip stays on the console's disk for good. The Alerts page shows only the last 12 hours, with the window fixed in `console.js` (`windowHours: 12`).

The owner wants a defined lifecycle that customers can be sold and told about:

1. **Live window.** New incidents stay on the Alerts page for 12 or 24 hours. The length depends on the customer's package and an admin can change it.
2. **Archive.** After the window, nothing is deleted. The incident and its photo and clip are moved to an archive folder.
3. **Two-year limit.** The archive keeps at most 2 years. Anything older is removed permanently.
4. **Calendar.** The archive is browsed with a calendar that has week, month and year views.
5. **Evidence download.** Someone who finds an incident can download it as evidence to hand to the police or an insurer, and the download is audited.

Why: it gives customers a clear, sellable retention promise and a way to answer "what happened on the 14th, and can I have the footage". It also settles the open business item "define a console retention period before the first customer" (documents Ruling D2-5).

## Decided by the owner

- The live window is 12 h or 24 h only. It depends on the package and is configurable by an admin.
- Past the window, incidents are moved to an archive folder, never deleted.
- The archive holds at most 2 years. Older items are removed.
- The calendar has week, month and year views.
- The archive is view-only. Acknowledge, escalate and false alarm are not available there.
- The audit trail records who opened an archived incident and who downloaded evidence, as well as each system move and removal.
- Package defaults:
  - Alert: 12 h.
  - Pro: 24 h.
  - Guarded: 24 h.
  - An admin can override the default.
- The incident detail has an evidence download: one zip containing the photo, the clip and a details sheet. Each download is audited.
- Approach A: one database, plus a real archive folder sorted by site and date.

## Goals

- An incident leaves the Alerts page once its site's window has passed. It then appears under its day in the Archive.
- Snapshot and clip files physically move from `media/` to `archive/<site_id>/<yyyy>/<mm>/<dd>/<incident_id>/`.
- Nothing in the archive is older than 2 years. A removal pass deletes the files and the records.
- The calendar opens quickly at every view and shows per-day counts, split by ALERT and REVIEW.
- The evidence zip is complete and self-describing.

## Non-goals

- Off-box, cloud or second-site copies of the archive. Backups remain a support item.
- Per-user roles. There is still one operator sign-in, so "admin" means Wardline staff changing a setting (see Constraints).
- Restoring an archived incident back to the live queue.
- Text search across the archive.
- Legal hold, which would mean exempting items from the 2-year removal.
- Footage beyond what the console already stores. The clip is the event clip the site box already uploads, and there is no continuous recording.

## Anti-goals (a failure even if it works)

- An ALERT, or any incident nobody has handled, disappears from the Alerts queue because its window ran out.
- Anything is deleted before it is 2 years old, or a file is lost mid-move.
- An archived photo or clip can be fetched without signing in, or an evidence download goes unaudited.
- The documents keep saying "no automatic expiry" after this ships, or promise a figure we cannot back.

## Constraints

- The stack is unchanged:
  - FastAPI/Starlette, Jinja and vanilla JS (strict CSP, no inline script);
  - SQLite in WAL mode;
  - pytest, Playwright e2e, ruff and pyright strict.
- Both looks (Navy frame and Control room), IBM Plex and US 12-hour times through `timefmt` / `Wardline.time.*` apply. Contrast must be AA for text and 3:1 for UI parts.
- Incidents can be on a site's demo clock (`demo_time`). Every window and age calculation uses `received_at`, the console's real receive time, never `started_at`.
- Calendar days are the site's local date, using the site's `timezone`, so "the 14th" means the customer's 14th.
- "Configurable by admin": the admin screens are still a Coming soon mockup. In this release the window is a per-site setting in `config/console/sites.yaml`, changed by Wardline staff. The Next phase mockup's Sites tab gains a matching "Console window: 12 h / 24 h" control, labelled as the mockup.
- Security:
  - Media is served only to a signed-in session, as today.
  - Archive paths are built from validated ids only. The existing `validate_incident_id` and site-id checks apply, and nothing is ever taken from user input.
  - The zip is built in memory or in a temp file, never at a public path.
- Licences: standard library only (`zipfile`). Permissive licences only.
- The 24-hour soak is running while this is built. There are no docker or stack runs until it ends; unit and e2e tests use their own ports.

## Approaches (owner picked A)

- **A. One database and a real archive folder (picked).** Records stay in `console.db` with an `archived_at` mark. A background task moves files into `archive/<site>/<yyyy>/<mm>/<dd>/<incident>/` and removes anything older than 2 years. The calendar counts come from the database.
  - Trade-off: the database keeps 2 years of rows, which is fine because they are small text rows.
- **B. A separate database per year.** Removal drops a whole year at a time. It means more code, and look-ups have to cross files at year edges.
- **C. Zipped bundles per day.** Compact, but slow to open and it needs a separate index. Dropped.

## Design

### Lifecycle

```
received ─► LIVE (Alerts page) ──window passed AND handled──► ARCHIVED ──received_at older than 2 years──► REMOVED
            12 h or 24 h per site                              archive/<site>/<y>/<m>/<d>/<id>/                files + rows deleted, audited
```

**"Handled" (my call).** An incident moves only when its status is final: `acknowledged`, `false_alarm` or `auto_closed`.
- `open` and `escalated` incidents stay on the Alerts page until someone handles them, however old they are. This is the anti-goal guard.
- Once handled, they move on the next pass if their window has already passed.

**Window.**
- Each site in `sites.yaml` gains an optional `package` field (`alert`, `pro` or `guarded`) and an optional `live_window_hours` field (12 or 24).
- The effective window is `live_window_hours` if set, otherwise the package default (alert 12, pro and guarded 24), otherwise 24 if neither is set. The fallback of 24 is my call: it is the longer, safer one.
- Any other value is a config error, shown in the Sites panel as config errors are today.

**Two years.** "Older than 2 years" means `received_at` is more than 730 days ago. I picked a fixed 730 days rather than calendar years so the cut-off is simple to test.

### Mover (background task in the console process)

The mover runs at start-up and then every 5 minutes. It follows the same pattern as the push worker.

1. Select the incidents that are due: not archived, final status, and `received_at` plus the site's window is before now. Work in batches of 200.
2. For each incident:
   1. Copy its media files to the archive path, using a temp name, then fsync and rename.
   2. Verify the size.
   3. In one transaction, update the `incident_media.path` rows and set `incidents.archived_at`.
   4. Delete the source files.
   This is crash-safe. A restart in the middle finds either the source still referenced (the copy is redone and overwritten), or the archive referenced with a leftover source (deleted on the next pass).
3. Removal: select archived incidents whose `received_at` is older than 730 days. Delete their files and empty day folders, then their `incident_media`, `pushes` and `incidents` rows. Audit rows older than 730 days are removed as well.
4. Each pass writes one audit row per action type, with actor `system` and the counts and ids: `archive moved` and `archive removed`. These summary rows are the last thing removed, after 730 days.

**Failures (my call).**
- If a move fails (disk full, I/O error), the incident stays live and is retried on the next pass.
- The failure is logged without paths that contain secrets.
- A banner on the Archive page reads "Archive moves are failing: <reason>". It clears once a pass succeeds.
- Nothing is ever deleted on a failed copy.

### Alerts page

**Owner decision: a new "Recently handled" list.** Today the Alerts page lists only unhandled incidents, so without a new list the window would be invisible.

- The Alerts page gains a "Recently handled" list next to the Escalated / in progress list.
- It shows every incident handled within its site's window, newest first. Each row shows:
  - time, site and camera;
  - verdict;
  - how it was handled: acknowledged, false alarm with its reason, or auto-closed;
  - which account handled it, and when.
- Clicking a row opens the normal incident detail with its photo and clip. The action buttons are not shown, because the incident is already handled.
- When its window passes, the row leaves the list and the incident appears in the Archive.
- Dismissed (auto-closed) incidents stay out of this list, as they stay out of the queue today. They remain on the Noise vs alerts page.
- The Escalated / in progress list drops its fixed 12-hour filter. Escalated incidents always show until they are handled.
- The header counts ("Tonight …") use each site's window instead of a fixed 12 hours.

- `GET /api/v1/incidents` returns only non-archived incidents.
- The fixed 12-hour browser window is replaced by the server's per-site window. Each incident carries its site's `live_window_hours`, or the API filters server-side; the planner chooses.
- Open and escalated incidents always show, as before.
- An incident that moves while it is selected keeps its detail visible, with a note "Moved to the Archive" and a link to it.

### Archive page (`/archive`, new nav item "Archive", after "Audit")

```
 Archive                                       Site [All sites ▾]   [Week] [Month] [Year]
 ┌──────────────────────────────────────────────────────────────────────────────┐
 │ ‹  December 2026  ›                                                           │
 │  Sun   Mon   Tue   Wed   Thu   Fri   Sat                                      │
 │        1     2     3     4     5     6                                        │
 │        ●2 ◐5       ●1                                                         │
 │  7     8     9    10    11    12    13      ● ALERT count   ◐ REVIEW count    │
 │  ...                                                                          │
 └──────────────────────────────────────────────────────────────────────────────┘
 Tue, Dec 2  ·  Warehouse A  ·  7 incidents
   10:42 PM  wh_dock   ALERT   Person after hours        Acknowledged by <account>
   11:05 PM  wh_yard   REVIEW  Vehicle in yard           False alarm: lights/shadows
```

- **Views.**
  - Week: seven days, with that week's incidents listed per day.
  - Month: a day grid with counts.
  - Year: twelve small month grids, with days shaded by count.
  - Default: Month, showing the current month.
- **Range.** Navigation stops at the oldest kept day (today minus 730 days) and at today. Days with no incidents show no badge.
- **Site filter.** All sites, or one site. Days use each incident's site-local date.
- **Day list.** Clicking a day lists that day's incidents: time, camera, verdict, description and final status with its actor.
- **Incident.** Clicking an incident opens a read-only detail: the photo and clip tabs, reasons, the action history from the audit trail, and **Download evidence**. It has no action buttons.
- **Space used.** The Archive page shows the disk space the archive uses, computed by the mover each pass. This replaces an invented sizing figure in the documents.
- **APIs (all require a session; the planner names them):**
  - per-day counts for a date range, by site, split by ALERT and REVIEW;
  - the incidents for one day;
  - archived incident detail;
  - media for an archived incident, which reuses the existing snapshot and clip routes with the path resolved from `incident_media`;
  - the evidence zip.
- **Auditing.** Opening an archived incident writes an audit row `archive viewed`, with actor = the signed-in account. Downloading writes `evidence downloaded`.

### Evidence download

- **Where.** On archived incidents, and also on live incidents. My call: the same need applies to fresh incidents and it is the same endpoint.
- **What.** A zip named `wardline-<site_id>-<yyyymmdd-hhmm>-<short id>.zip` containing:
  - `snapshot.jpg` and `clip.mp4`, when present;
  - `details.txt`, a plain US-English sheet: incident id, site, camera, local date and time with time zone, verdict, labels, rules and reasons, description, status, and the full action history with accounts, times and notes;
  - `details.json`, the same data as JSON.
- **Audit.** Each download writes an audit row with the account and the time.

### Next phase mockup

The Sites tab gains a "Package" select and a "Console window" select (12 h / 24 h), with defaults from the package. It stays inside the existing mockup banner, and nothing is saved.

### Documents (sitewatch.docs)

- Replace the D2-5 "no automatic expiry" statement everywhere with the new lifecycle: live window 12 or 24 hours by package, then the archive, removed after 2 years.
- Update the package tables: Alert 12 h, Pro and Guarded 24 h, configurable.
- User guide: a new chapter, "Find past incidents in the Archive", covering the calendar views, opening an incident and downloading evidence. It gets new screenshots, captured with the clean seed.
- Admin guide: the `sites.yaml` `package` and `live_window_hours` fields, the archive folder location, and backups that include `archive/`. Disk planning reads "check the space used on the Archive page"; there is no invented figure.
- Keep the existing source footnotes, with neutral titles (Ruling D5-2).

## Builder-check answers (my calls)

- **Late updates to an archived incident** (the site outbox can deliver hours late).
  - If a late upsert would reopen the incident (verdict raised, or an auto-closed incident no longer DISMISSED), the incident is un-archived. Its files move back to `media/`, `archived_at` is cleared, and it returns to the Alerts queue as `open`. An audit row `archive returned` is written. This is the anti-goal guard. The "no restoring" non-goal means only that there is no manual restore.
  - Other late upserts and late snapshot or clip uploads are applied in place, and new media is written straight into the incident's archive folder.
- **Which timestamp.**
  - Migration: add a `first_received_at` column. It is set once, on insert, and never overwritten. Existing rows are backfilled from `received_at`.
  - Driven by `first_received_at`: the calendar day (site-local), the archive folder date, the 2-year age and the live-window start.
  - Window start rule (the owner chose the "Recently handled" list): an incident's live window starts when it is handled (acknowledged, marked false alarm or auto-closed). It is archived once a full window has passed since then. Dismissed incidents auto-close on arrival, so their window starts at `first_received_at`.
  - Once archived, the folder date never changes.
- **Dismissed incidents** (DISMISSED verdict, `auto_closed`).
  - They are moved and kept for 2 years like everything else ("nothing is deleted").
  - Calendar badges count ALERT and REVIEW only.
  - The day list has a "Show dismissed" switch, off by default.
  - Dismissed incidents can be opened and downloaded.
  - The Noise vs alerts page counts live and archived incidents alike for its time range, so its numbers do not drop when files move.
- **Compose.** Add a bind mount for `data/archive` to the console service, next to `data/db` and `data/media`. Without it the archive is lost when the container is recreated. Backups must include `archive/`.

## Left to the builder

- Endpoint names and payload shapes.
- Whether the per-site window filter runs server-side or client-side, as long as open and escalated incidents always show.
- The calendar's visual detail within the brand: badge style and year-view shading scale.
- Mover batch size and interval. The defaults above can be tuned, and the clock is injected for tests.
- How the database migration adds `archived_at`, following the existing `_MIGRATIONS` pattern, plus an index on `(archived_at, received_at)`.
