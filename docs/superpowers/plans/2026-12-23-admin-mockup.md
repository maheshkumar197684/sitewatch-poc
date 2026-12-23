# Admin and Setup Mockup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the console's `/next-phase` page into a multi-tab clickable mockup (login, role switcher, users, sites, zones, rules, alert routing) seeded with the real sites and rules, with nothing saved.

**Architecture:** A new read-only JSON endpoint `GET /api/v1/mockup/setup` (behind the existing operator auth) returns the real site and rule configuration, loaded with the site agent's own `load_sites`, plus the newest snapshot incident per camera. The `/next-phase` template becomes a tabbed shell; `next_phase.js` fetches the seed and renders every tab client-side with in-page state only. Compose mounts `config/sites` and `config/rules` read-only into the console.

**Tech Stack:** Python 3.12, FastAPI, Jinja2, vanilla JS (no framework, no inline scripts — CSP `default-src 'self'`), pytest, Playwright e2e.

**Spec:** `docs/superpowers/specs/2026-12-23-admin-mockup-design.md`

## Global Constraints

- Every mockup screen shows the badge text exactly `Next phase — not live` (existing test asserts it).
- Nothing is saved: no POST/PUT/DELETE routes, no DB writes, no file writes from the mockup.
- No second real login; the page and the endpoint stay behind the existing operator session (`_operator` redirect for the page, `require_operator` for `/api/v1`).
- No secret, password hash, site key or RTSP URL in the endpoint response or the page.
- No wording implying identity recognition, "never misses", or AI decision-making. The rules tab shows exactly: `Anything that might be a person is never silently dropped: if a rule cannot decide, it goes to REVIEW.`
- CSP unchanged: no inline `<script>` bodies, no inline event handlers, no external assets.
- Fictional users only: `Alex Admin` (Admin), `Sam Supervisor` (Supervisor), `Gita Guard` (Guard), emails `@example.com`.
- Roles exactly `Admin`, `Supervisor`, `Guard`; tabs exactly `Login`, `Users`, `Sites`, `Zones`, `Rules`, `Alert routing`.
- Role access: Admin all tabs; Supervisor `Sites`, `Rules`, `Alert routing` (read + schedule/sensitivity edits), `Users` and `Zones` greyed with `Admins only`; Guard every tab greyed with `Guards use the live console only` except `Login`.
- Works at 1920x1080, 100 % zoom; tabs keyboard-navigable (arrow keys, `role="tablist"`/`tab`/`tabpanel`, `aria-selected`, `aria-disabled` for greyed tabs); every input has a `<label>`.
- Ruff, ruff format, pyright strict clean; no new runtime dependencies.

## Review Focus

- Config dirs missing or unreadable in the console container → endpoint returns `{"sites": [], "error": "Site configuration not available"}` with 200, page shows that note instead of breaking.
- A site file with a YAML error → same graceful note (ConfigError caught), never a 500 and never the raw exception text in the response.
- A camera with no stored snapshot → zones tab shows a labelled placeholder frame (`No snapshot yet — placeholder`), drawing still works.
- Switching role while on a now-forbidden tab → view moves to the first allowed tab; greyed tabs cannot be activated by click or keyboard.
- Long names / many rules (care site has several) → tables scroll inside their card; no horizontal page scroll at 1920 px.

---

### Task 1: Seed endpoint with the real configuration

**Files:**
- Create: `src/sitewatch/console/setup_mockup.py`
- Modify: `src/sitewatch/console/settings.py` (`ConsoleSettings`: add `setup_sites_dir: Path | None = None`, `setup_templates_dir: Path | None = None`; `from_env` reads `SITEWATCH_SETUP_SITES_DIR`, `SITEWATCH_SETUP_TEMPLATES_DIR`, empty → None)
- Modify: `src/sitewatch/console/db.py` (add `Repository.latest_snapshot_by_camera`)
- Modify: `src/sitewatch/console/operator_api.py` (add the route)
- Modify: `docker-compose.yml` (console: `./config/sites:/app/config/sites:ro`, `./config/rules:/app/config/rules:ro`, env `SITEWATCH_SETUP_SITES_DIR=/app/config/sites`, `SITEWATCH_SETUP_TEMPLATES_DIR=/app/config/rules/templates`)
- Modify: `.env.example` only if the vars are documented there for local runs (comment that compose sets them)
- Test: `tests/console/test_setup_mockup.py`

**Interfaces:**
- Produces: `build_setup_seed(sites_dir: Path | None, templates_dir: Path | None, snapshots: Mapping[tuple[str, str], str]) -> dict[str, object]` — returns `{"sites": [SiteSeed...], "error": str | None}` where each site is `{"site_id", "name", "site_type", "timezone", "schedule": [{"days": sorted list, "start": "HH:MM", "end": "HH:MM"}], "cameras": [{"name", "zones": [...], "snapshot_incident_id": str | None}], "rules": [{"id", "description", "kind", "objects", "zones", "cameras", "min_duration_s", "min_score", "verdict_on_match", "priority", "schedule"}]}`; sites sorted by `site_id`.
- Produces: `Repository.latest_snapshot_by_camera() -> dict[tuple[str, str], str]` — `(site_id, camera) -> incident_id` of the newest incident (by `started_at`) that has a stored `snapshot` media row.
- Produces: `GET /api/v1/mockup/setup` → JSON as above (operator auth via the router dependency).
- Consumes: `sitewatch.site_agent.config.load_sites(sites_dir, templates_dir) -> dict[str, SiteConfig]`, `ConfigError`.

- [ ] **Step 1: Write the failing tests** in `tests/console/test_setup_mockup.py`:
  - `test_seed_contains_every_real_rule` — `build_setup_seed(Path("config/sites"), Path("config/rules/templates"), {})`; assert site ids == `["care-d", "construction-b", "retail-c", "warehouse-a"]`, and the set of rule ids equals the set from `load_sites(...)` over the same dirs; `construction-b` has a rule `CON-01` with `objects == ["person"]`, `zones == ["perimeter", "equipment_yard"]`, `min_duration_s == 5`.
  - `test_seed_has_no_secrets` — serialise to JSON; assert none of `key_hash`, `rtsp://`, `password`, `$argon2` appears.
  - `test_seed_missing_dirs` — `build_setup_seed(None, None, {})` and with a nonexistent path → `{"sites": [], "error": "Site configuration not available"}`.
  - `test_seed_bad_yaml` — tmp sites dir with `bad.yaml` containing `name: [` → same error dict; the exception text is not in the result.
  - `test_snapshot_mapping` — passes `{("construction-b", "con_yard"): "inc-1"}` → that camera's `snapshot_incident_id == "inc-1"`, others `None`.
  - `test_latest_snapshot_by_camera` (uses the repo fixture): two incidents same camera, both with snapshot media, different `started_at` → newest id returned; an incident without snapshot is ignored.
  - `test_mockup_endpoint_requires_auth` — unauthenticated `GET /api/v1/mockup/setup` → 401 (match the existing operator API behaviour); `test_mockup_endpoint_ok(authed)` → 200 and `"sites"` key, with settings pointing at the repo's `config/` dirs.
- [ ] **Step 2: Run** `uv run pytest -q tests/console/test_setup_mockup.py` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `setup_mockup.py` (catch `ConfigError`, `OSError`, `yaml.YAMLError` and any pydantic `ValidationError` → error dict; log the exception at WARNING without the file contents), the settings fields, the repository method (one SQL query joining incidents with media where kind = 'snapshot'), and the route (calls `repo.latest_snapshot_by_camera()` then `build_setup_seed` via `asyncio.to_thread` or a sync route).
- [ ] **Step 4: Run** `uv run pytest -q tests/console` — Expected: all pass.
- [ ] **Step 5: Run** `uv run ruff check . && uv run ruff format --check . && uv run pyright` and `docker compose config -q` — Expected: clean.
- [ ] **Step 6: Commit** `feat(console): real site and rule seed for the setup mockup`

### Task 2: Mockup shell — banner, tabs, role switcher, login, users, sites

**Files:**
- Modify: `src/sitewatch/console/templates/next_phase.html` (replace the single form with: banner, `Viewing as` select, `role="tablist"` with the six tabs, one `tabpanel` per tab, empty containers filled by JS)
- Modify: `src/sitewatch/console/static/js/next_phase.js` (rewrite)
- Modify: `src/sitewatch/console/static/css/app.css` (tab, greyed-tab, mock-table styles; reuse existing card/field/badge classes)
- Test: `tests/console/test_web.py` (update `test_next_phase_is_labelled_mockup`), `tests/e2e/test_console_ui.py`

**Interfaces:**
- Consumes: `GET /api/v1/mockup/setup` (Task 1).
- Produces (for Task 3, in `next_phase.js`): a module-level `state = {role, tab, seed, users, drawings, routing}` and `registerTab(name, render)` where `render(panelEl, state)` builds the panel with `textContent`/DOM APIs only; `ROLE_ACCESS` constant implementing the Global Constraints access table; `canUse(role, tab) -> boolean`.

- [ ] **Step 1: Update the server test** — `test_next_phase_is_labelled_mockup`: assert `Next phase — not live`, `role="tablist"`, each of the six tab labels, and `Viewing as` are in the HTML; drop the `type="range"` assertion (sensitivity moves into the Rules tab in Task 3, where Task 3's e2e test covers it).
- [ ] **Step 2: Write e2e tests** in `tests/e2e/test_console_ui.py`:
  - `test_mockup_tabs_and_roles` — login, open `/next-phase`; as `Admin` every tab activates; switch to `Supervisor` while on `Users` → active tab becomes `Sites`, `Users` has `aria-disabled="true"` and text `Admins only`, clicking it changes nothing; switch to `Guard` → only `Login` usable and the message `Guards use the live console only` is shown.
  - `test_mockup_login_screen` — `Login` tab has user, password, `Forgot password`, optional 2-step code field, and the note `Mockup: any input works`; submitting shows `Signed in as Admin (mockup)` and makes no network request other than static assets (assert via `page.on("request")` that no POST is sent).
  - `test_mockup_users_add` — `Users` lists the three fictional users; filling Add user (name, email, role, sites, temporary password) adds a row; `Reset password` on a row shows `Temporary password sent (mockup)`; reload → the added row is gone.
  - `test_mockup_sites_real_data` — `Sites` shows the four real site names with time zone and `18:00–06:00` hours from the seed and each site's cameras.
  - `test_mockup_keyboard_tabs` — focus the tablist, ArrowRight moves selection, greyed tabs are skipped.
- [ ] **Step 3: Run** `uv run pytest -q tests/console/test_web.py tests/e2e -k mockup` — Expected: FAIL.
- [ ] **Step 4: Implement** the template, JS shell (fetch seed with `credentials: "same-origin"`; on `error` show the note in every data tab), `Login`, `Users`, `Sites` panels, and CSS.
- [ ] **Step 5: Run** the same tests, then `uv run pytest -q` — Expected: PASS, no warnings.
- [ ] **Step 6: Commit** `feat(console): next-phase mockup shell with roles, login, users and sites`

### Task 3: Zones drawing, rules, alert routing; demo docs

**Files:**
- Modify: `src/sitewatch/console/static/js/next_phase.js` (register `Zones`, `Rules`, `Alert routing`)
- Modify: `src/sitewatch/console/static/css/app.css`
- Modify: `docs/demo-runbook.md` ("Next phase" talking points: who does what per role; the three tabs that answer "what is an alert" and "who gets messaged")
- Modify: `tests/e2e/capture_screens.py` (capture one screenshot per tab)
- Test: `tests/e2e/test_console_ui.py`

**Interfaces:**
- Consumes: Task 2's `registerTab`, `state`, `canUse`; Task 1's seed (`cameras[].snapshot_incident_id`, `rules[]`).
- Snapshot image URL: the existing authenticated route `/api/v1/incidents/{incident_id}/snapshot`.

- [ ] **Step 1: Write e2e tests:**
  - `test_mockup_zone_drawing` — `Zones`: pick site `Construction B`, camera `con_yard`; the frame shows the placeholder text `No snapshot yet — placeholder` (test DB has none); click 4 points on the frame, name `fence`, press `Save zone (mockup)` → a list item `fence (4 points)` appears and an SVG polygon with 4 points is drawn; `Undo point` removes the last point before saving.
  - `test_mockup_zone_snapshot` — with an incident + snapshot seeded for `con_yard`, the frame is an `<img>` whose `src` ends with `/snapshot`.
  - `test_mockup_rules_real` — `Rules` for `Construction B` lists `CON-01` and `CON-02` with their objects, zones, `5 s` and verdict `ALERT`; the fixed sentence from Global Constraints is present; `Add rule` form (who, where, how long, when, result ALERT/REVIEW, sensitivity `type="range"`) adds a row marked `new (mockup)`; as `Supervisor` the hours and sensitivity are editable but `Add rule` is hidden.
  - `test_mockup_routing` — `Alert routing` shows per site: ALERT → `Console`, `Phone push`, `Sound`; REVIEW → `Console`; escalation input `Escalate to supervisor if not acknowledged in` with default `5` minutes; changing the guard list updates the summary sentence `ALERTs at Construction B go to: …`.
- [ ] **Step 2: Run** `uv run pytest -q tests/e2e -k mockup` — Expected: new tests FAIL.
- [ ] **Step 3: Implement** the three panels. Drawing: SVG overlay on the frame, click adds a normalised point (0–1, 3 decimals), shape closes on save; state only.
- [ ] **Step 4: Run** `uv run pytest -q` and `uv run ruff check . && uv run ruff format --check . && uv run pyright` — Expected: PASS/clean, no warnings.
- [ ] **Step 5: Update** `docs/demo-runbook.md` and `capture_screens.py`; run the capture script if the stack is up and drop screenshots in the workspace (not committed).
- [ ] **Step 6: Commit** `feat(console): mockup zones, rules and alert routing; runbook talking points`

### Task 4: Live check on the rebuilt stack

**Files:** none unless a defect is found.

- [ ] **Step 1:** `docker compose --profile demo up -d --build`; wait until healthy.
- [ ] **Step 2:** `SITEWATCH_STACK=1 uv run --env-file .env pytest -m stack tests/stack -v` — Expected: same pass/skip as before (8 passed, 1 skipped with the notify profile).
- [ ] **Step 3:** In the browser (or Playwright against `http://127.0.0.1:8080`): `/next-phase` shows the four real sites; `GET /api/v1/mockup/setup` returns them; no error note.
- [ ] **Step 4:** Leave the stack as found (up if it was up).

---

## Addendum: Admin create/edit/delete (spec addendum 2026-12-23)

Tasks 5 and 6 run before Task 4 (Task 4 waits for the soak). All Global Constraints still apply. Added constraints:
- Delete confirmation is in-page with buttons exactly `Yes` and `Cancel` after the text `Delete?`; no `window.confirm`/`alert`/`prompt`.
- Every create/edit/delete control is hidden (not just disabled) unless role is `Admin`; Supervisor keeps hours + sensitivity edits only.
- Cross-tab effects live in `state` only: deleting a user removes them from routes; deleting a site removes its cameras' zones, its rules and its routes from the view; renaming a zone updates rules that reference it.
- One JS file per tab under `static/js/mockup/` (`users.js`, `sites.js`, `zones.js`, `rules.js`, `routing.js`), plus `next_phase.js` as the shell (state, registerTab, ROLE_ACCESS, canUse, shared helpers `confirmDelete(container, label, onYes)` and an edit-row helper); all loaded with `defer` from `next_phase.html` in that order after the shell.

### Task 5: Split per tab; shared CRUD helpers; Users and Sites CRUD

**Files:** Modify `static/js/next_phase.js`, `templates/next_phase.html`, `static/css/app.css`; Create `static/js/mockup/{login,users,sites,zones,rules,routing}.js` (move existing tab code unchanged first, commit, then add CRUD); Test `tests/e2e/test_console_ui.py`, `tests/console/test_web.py` (scripts referenced, served 200).

**Interfaces — Produces:** `window.SiteWatchMockup.confirmDelete(container: Element, label: string, onYes: () => void)`; `state.sites` (editable copy of `seed.sites`, created on seed arrival) used by every tab instead of `seed.sites`; `state.routes` (Task 6 fills it).

- [ ] Step 1: move tabs into per-tab files with no behaviour change; full e2e mockup tests pass; commit `refactor(console): one file per mockup tab`.
- [ ] Step 2: failing e2e tests:
  - `test_mockup_users_edit_delete` — edit Sam Supervisor's email → row shows the new email; Delete on Gita Guard → `Delete?` with `Yes`/`Cancel`; Cancel keeps the row; Yes removes it; reload restores 3 users.
  - `test_mockup_sites_crud` — add site `Depot E` (type warehouse, timezone `Europe/London`, hours 19:00–07:00, camera `depot_gate`) → card shows it; edit its name to `Depot East` → card updates; delete `Retail C` → warning mentions zones, rules and routes; after Yes the Rules tab no longer lists Retail C rules.
  - `test_mockup_crud_hidden_for_supervisor` — as Supervisor on Sites and Rules no `Add`, `Edit` or `Delete` buttons are visible; hours inputs still editable.
  - `test_mockup_delete_keyboard` — Tab to a Delete button, Enter, focus lands on `Cancel`; Escape cancels.
- [ ] Step 3: implement; `uv run pytest -q` + ruff/format/pyright clean; commit `feat(console): mockup users and sites create, edit, delete`.

### Task 6: Zones, Rules and Alert routing CRUD

**Files:** Modify `static/js/mockup/{zones,rules,routing}.js`, `static/css/app.css`, `docs/demo-runbook.md` (talking points: Admin can add, change and remove everything; Supervisor only hours/sensitivity); Test `tests/e2e/test_console_ui.py`.

**Interfaces — Consumes:** `confirmDelete`, `state.sites`, `state.users` (Task 5). **Produces:** `state.routes = [{id, sites: string[] | "all", verdict: "ALERT"|"REVIEW", channels: string[], people: string[], escalate_min: number}]`, seeded with ALERT→Console+Phone push+Sound, escalate 5, and REVIEW→Console.

- [ ] Step 1: failing e2e tests:
  - `test_mockup_zones_rename_delete` — draw and save zone `fence`; rename to `fence_north` → list shows it and any rule using it shows the new name; delete a seeded zone used by a rule → warning names that rule id.
  - `test_mockup_rules_edit_delete` — edit `CON-01` min duration to 10 → row shows `10 s` and `edited (mockup)`; delete it with Yes → row gone; reload → back.
  - `test_mockup_routing_crud` — two default routes listed; add route (REVIEW, site Care D, person Sam Supervisor, Phone push) → listed; edit its escalation to 10; delete it; deleting user Sam Supervisor in Users removes him from every route.
- [ ] Step 2: implement; `uv run pytest -q` + lint clean; update the runbook; commit `feat(console): mockup zones, rules and routing create, edit, delete`.

### Task 7: Camera list for large sites (spec addendum 2)

**Files:** Modify `static/js/mockup/sites.js`, `static/css/app.css`; Test `tests/e2e/test_console_ui.py`.

**Interfaces — Consumes:** `confirmDelete(container, label, onYes, warning?)`, `adminOnly`, `invalidate`, `state.sites` (cameras `{name, zones, snapshot_incident_id}`; rules have `cameras: string[]`).

- [ ] Step 1: failing e2e tests:
  - `test_mockup_camera_list_add_rename_remove` — edit `Construction B`: list shows its real camera; `Add camera` `gate_2` → new row; rename the real camera → Zones tab camera select shows the new name with its zones kept, and rules that named the old camera show the new name; Remove `gate_2` → `Delete?`, Yes → row gone; no comma-separated `Cameras` text box exists.
  - `test_mockup_camera_remove_warns` — removing a camera that has zones shows the zone count; if a rule names only that camera the warning names the rule id.
  - `test_mockup_camera_search_many` — mocked seed site with 25 cameras: `Search cameras` with `dock` shows only matching rows in both the edit form and the site card; no sideways page scroll at 1920 px.
  - Validation: empty or duplicate camera name → inline message, not added.
- [ ] Step 2: implement; full `uv run pytest -q` + ruff/format/pyright clean; commit `feat(console): mockup camera list with add, rename, remove and search`.

### Task 8: Find cameras (spec addendum 3)

**Files:** Modify `static/js/mockup/sites.js` (or create `static/js/mockup/find_cameras.js` loaded after `sites.js` if sites.js would grow past ~600 lines; then add it to `next_phase.html` and the scripts-served test), `static/css/app.css`; Test `tests/e2e/test_console_ui.py`.

**Interfaces — Consumes:** `state.sites`, `adminOnly`, `invalidate`, the camera-name validation from Task 7 (reuse it, do not duplicate).

- [ ] Step 1: failing e2e tests:
  - `test_mockup_find_cameras_flow` — on `Warehouse A` press `Find cameras` → `Scanning the site network… (mockup)` then a results table with at least 4 devices and `Already added` on the existing camera's row; tick two, set names, enter a login, `Test login` → both `Reachable — 2 streams found (mockup)`; `Add selected` → `2 cameras added (mockup)`; the Zones tab camera select now lists them; the password input is empty; reload → gone.
  - `test_mockup_find_cameras_login_failed` — ticking the fixed failing example → `Login failed (mockup)`; `Add selected` does not add it.
  - `test_mockup_find_cameras_names_validated` — a duplicate or invalid name shows an inline message and blocks adding.
  - `test_mockup_find_cameras_hidden_for_supervisor` — no `Find cameras` button as Supervisor.
  - The page text contains `Mockup: no network scan happens.` and the "do not answer a scan" note; no real brand names (assert none of `Hikvision`, `Dahua`, `Axis`, `Hanwha`, `Reolink` appear).
- [ ] Step 2: implement; full `uv run pytest -q` + ruff/format/pyright clean; commit `feat(console): mockup find cameras flow`.
