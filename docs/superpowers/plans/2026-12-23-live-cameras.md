# Live Cameras View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A console "Live cameras" page showing a refreshing picture (~every 2 s while watched) of every camera, relayed by the site agent over the existing site-key link, with ALERT/REVIEW highlighting.

**Architecture:** The site agent gets a `LiveRelay` thread that fetches Frigate's `latest.jpg` per camera and PUTs it to the console over its own HTTP client, fast while the console says someone is watching and slow otherwise; nothing is queued. The console keeps the newest picture per `(site_id, camera)` in a lock-protected in-memory `LiveStore`, serves it to operators, and tracks "watching" per site. A new `/live` page renders the grid client-side.

**Tech Stack:** Python 3.12, FastAPI, httpx, Jinja2, vanilla JS (CSP `default-src 'self'`), pytest, Playwright e2e.

**Spec:** `docs/superpowers/specs/2026-12-23-live-cameras-design.md` (including "Builder-check answers").

## Global Constraints

- Live pictures are never written to disk or the database and never enter the outbox; failures are skipped, not retried.
- Live traffic uses its own `httpx.Client` in the agent (connect 2 s, total 5 s) — never the Forwarder's client.
- Ingest routes use `require_site`; operator routes use `require_operator` under `/api/v1`; the page uses the existing `_operator` redirect.
- Camera names match `^[A-Za-z0-9_-]{1,64}$`; pictures must start with JPEG magic `ff d8 ff`; `LIVE_PICTURE_MAX = 512 * 1024` bytes (413 over it); at most 64 cameras per site in the store (429 for a 65th new camera).
- Timing values: agent `LIVE_INTERVAL_S` default `2`, `LIVE_IDLE_INTERVAL_S` default `30`, `LIVE_ENABLED` default `1`; console watching window `10` s; picture expiry `60` s; Frigate fetch `GET {FRIGATE_URL}/api/{camera}/latest.jpg?h=360`.
- Page copy exactly: nav label `Live cameras`; header note `Live pictures, refreshed about every 2 seconds. Not recorded here.`; tile states `No live picture yet`, `No recent picture` (picture older than 10 s), `Camera offline`; picture age `updated N s ago`.
- Audit: one `live_view_opened` entry per page load, actor = operator, `incident_id` None, detail `{}`.
- No face, plate or identity features or wording. All times UTC-aware via the injected clock.
- Secrets only in `.env`; `.env.example` documents every new variable; URLs logged only via `redact_url`.
- Ruff, ruff format, pyright strict clean; no new runtime dependencies.
- A 24 h soak is running: implementers run no `docker`/`docker compose` command, touch no ports 8080/8971/2586/8090 and nothing under `C:\cctv-data`, and run no stack-marked tests. Task L4 (live check) waits until the soak ends.

## Review Focus

- A picture PUT with site A's key for a camera that belongs to site B's heartbeat → stored under site A only; never shown under site B.
- Console restarted (store empty) while the page is open → tiles show `No live picture yet`, then recover without a reload.
- Frigate down or returning non-JPEG → the relay logs at most once a minute per site and keeps running; incidents and heartbeats unaffected.
- 25 cameras on one site → only on-screen tiles refresh, never more than 4 picture requests in flight, no sideways page scroll at 1920 px.
- Clock: a site agent on a DemoClock → ages computed from the console clock at receipt, never from agent time.

---

### Task L1: Console live store and API

**Files:**
- Create: `src/sitewatch/console/live.py` (`LiveStore`, routes)
- Modify: `src/sitewatch/console/app.py` (create `app.state.live = LiveStore(clock)`, include the two routers)
- Modify: `src/sitewatch/console/db.py` (add `Repository.open_verdicts_by_camera() -> dict[tuple[str, str], str]` if no equivalent exists, and a way to read each site's latest heartbeat cameras + online/offline if not already exposed)
- Test: `tests/console/test_live.py`

**Interfaces — Produces:**
- `LiveStore(clock: Clock)` with `put(site_id: str, camera: str, jpeg: bytes) -> None` (raises `LiveFull` for a 65th camera), `get(site_id, camera) -> tuple[bytes, datetime] | None` (None when older than 60 s), `ages(site_id) -> dict[str, float]`, `mark_watched(site_id) -> None`, `watching(site_id) -> bool` (marked within 10 s).
- Ingest (prefix `/api/v1/ingest`): `PUT /live/{camera}` body `image/jpeg` → `{"watching": bool}`; `GET /live/demand` → `{"watching": bool}`.
- Operator (prefix `/api/v1`): `GET /live/cameras` → `{"sites": [{"site_id", "name", "cameras": [{"camera", "status": "online"|"offline"|"unknown", "age_s": float|None, "verdict": "ALERT"|"REVIEW"|None, "incident_id": str|None}]}]}` sorted by site then camera; `GET /live/{site_id}/{camera}.jpg` → JPEG with `Cache-Control: no-store`, 404 when none, and `mark_watched(site_id)`.

- [ ] **Step 1: Write failing tests** in `tests/console/test_live.py`:
  - `test_store_put_get_and_expiry` — put, get returns bytes; advance FakeClock 61 s → None.
  - `test_store_watching_window` — mark_watched; watching True; advance 11 s → False.
  - `test_store_camera_cap` — 64 cameras OK, 65th new camera raises `LiveFull`; replacing an existing one still works.
  - `test_ingest_live_auth_and_validation` — no/invalid key 401; bad camera name 422; non-JPEG 415; 512 KB + 1 → 413; 65th camera 429; valid → 200 `{"watching": false}`.
  - `test_ingest_live_site_isolation` — site A key PUTs camera `con_yard` → `GET /api/v1/live/construction-b/con_yard.jpg` is 404 and `/live/<site A>/con_yard.jpg` returns the bytes.
  - `test_operator_picture_marks_watching` — operator GET picture → next ingest PUT replies `{"watching": true}` and `GET /live/demand` too; unauthenticated operator GET → 401.
  - `test_live_cameras_list` — heartbeat with cameras {cam1: online, cam2: offline} plus a picture for cam3 → list has cam1 online age None, cam2 offline, cam3 status `unknown` with an age; an open ALERT incident on cam1 → `verdict == "ALERT"` and its incident_id; ages come from the console clock.
  - `test_live_never_touches_disk` — after puts, the media dir and DB contain no live picture (no new files, no new rows).
- [ ] **Step 2: Run** `uv run pytest tests/console/test_live.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `live.py` and the wiring. Read the request body with the existing `read_capped` helper; `threading.Lock` around the store.
- [ ] **Step 4: Run** the focused tests, then `uv run pytest -q` + ruff, ruff format --check, pyright — Expected: PASS, clean.
- [ ] **Step 5: Commit** `feat(console): in-memory live picture store and API`

### Task L2: Site agent live relay

**Files:**
- Create: `src/sitewatch/site_agent/live_relay.py`
- Modify: `src/sitewatch/site_agent/frigate_api.py` (add `FrigateMedia.latest_frame(camera: str) -> bytes | None`: validates the camera name, `GET /api/{camera}/latest.jpg?h=360`, timeout 5 s, JPEG magic check)
- Modify: `src/sitewatch/site_agent/app.py` (build and start the relay when `LIVE_ENABLED` is not `0`; own `httpx.Client`; close it on stop)
- Modify: `.env.example` (document `LIVE_ENABLED`, `LIVE_INTERVAL_S`, `LIVE_IDLE_INTERVAL_S`), `docker-compose.yml` site-agent env pass-through with the defaults (edit only; do not run compose)
- Test: `tests/site_agent/test_live_relay.py`

**Interfaces — Consumes:** L1's `PUT /api/v1/ingest/live/{camera}` and `GET /api/v1/ingest/live/demand` replies `{"watching": bool}`; `SiteAgent.sites -> dict[str, SiteConfig]` (current, hot-reloaded; `SiteConfig.cameras[].name`); the per-site keys parsed from `SITE_API_KEYS`.
**Produces:** `LiveRelay(sites: Callable[[], Mapping[str, SiteConfig]], keys: Mapping[str, str], central_url: str, frames: Callable[[str], bytes | None], http: httpx.Client, clock: Clock, interval_s: float = 2.0, idle_interval_s: float = 30.0)` with `run_once() -> None` (one scheduling pass: for each site with a key, if due, send each camera's frame in turn; if not watching and fast-not-due, poll demand) and `run(stop: threading.Event) -> None`.

- [ ] **Step 1: Write failing tests** (httpx `MockTransport`, FakeClock):
  - `test_idle_pace` — console replies watching false: first pass sends every camera once; passes within the next 30 s send no frames but poll `/live/demand` at most once per 2 s per site; at 30 s frames are sent again.
  - `test_fast_pace_when_watching` — demand true → frames for that site every 2 s; the other site stays idle.
  - `test_failures_skipped_and_throttled` — frame fetch returns None → no PUT; console 500 / connect error → no exception escapes, no retry within the pass, warning logged at most once per 60 s per site (caplog).
  - `test_site_without_key_skipped` — no PUT for a site missing from keys.
  - `test_uses_site_key_header_and_paths` — PUT goes to `{central}/api/v1/ingest/live/{camera}` with `X-Site-Key` of that site and `Content-Type: image/jpeg`.
  - `test_hot_reloaded_cameras` — `sites()` returning a new camera list → next pass uses it.
  - `test_latest_frame_validation` (frigate_api) — bad camera name → None without a request; non-JPEG → None; good → bytes; URL has `?h=360`.
  - `test_app_live_disabled` (test_app_env) — `LIVE_ENABLED=0` → no relay built; defaults parsed; invalid number → clear ValueError.
- [ ] **Step 2: Run** `uv run pytest tests/site_agent/test_live_relay.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** The relay never touches the outbox or the Forwarder; a cycle longer than the interval starts the next one straight away with no backlog.
- [ ] **Step 4: Run** focused tests, then `uv run pytest -q` + lint — Expected: PASS, clean.
- [ ] **Step 5: Commit** `feat(site-agent): live picture relay to the console`

### Task L3: Live cameras page

**Files:**
- Create: `src/sitewatch/console/templates/live.html`, `src/sitewatch/console/static/js/live.js`
- Modify: `src/sitewatch/console/web.py` (`GET /live`: `_operator` redirect, audit `live_view_opened`, render with active `live`), `templates/base.html` (nav `Live cameras` between Console and Noise vs alerts), `static/css/app.css`
- Modify: `docs/demo-runbook.md` (what to show on Live cameras; limits: ~0.5 fps, not recorded), `README.md` (one line; single console process note)
- Test: `tests/console/test_web.py`, `tests/e2e/test_console_ui.py`

**Interfaces — Consumes:** L1 `GET /api/v1/live/cameras`, `GET /api/v1/live/{site_id}/{camera}.jpg`, existing `/api/v1/stream` SSE.

- [ ] **Step 1: Write failing tests:**
  - `test_live_page_requires_login_and_audits` (test_web) — anonymous → redirect to login; logged in → 200 with the header note text, nav link `Live cameras` with `aria-current` on this page; one `live_view_opened` audit row per load.
  - `test_live_grid_shows_cameras_and_refreshes` (e2e) — ingest a picture for a seeded site's camera via the site key → tile shows the image and `updated N s ago`; ingest a second picture → the image request repeats within ~3 s (count image requests via `page.on("request")`).
  - `test_live_tile_states` (e2e) — camera with no picture → `No live picture yet`; offline heartbeat camera → `Camera offline`; picture older than 10 s (advance the server FakeClock) → `No recent picture` and the tile greyed.
  - `test_live_alert_highlight` (e2e) — an open ALERT incident on a camera → tile has the ALERT badge linking to that incident; acknowledging/closing it removes the badge after the next refresh.
  - `test_live_many_cameras` (e2e) — 25 cameras with pictures on one site: no sideways page scroll at 1920 px; site filter shows only that site; never more than 4 picture requests in flight (track request/response events); off-screen tiles not requested until scrolled into view.
  - `test_live_tile_keyboard_enlarge` (e2e) — Tab to a tile, Enter opens the large view, Escape closes and returns focus.
- [ ] **Step 2: Run** `uv run pytest -q tests/console/test_web.py tests/e2e -k live` — Expected: FAIL.
- [ ] **Step 3: Implement** the page, JS (DOM APIs only, no inline script), CSS, docs.
- [ ] **Step 4: Run** focused tests, then `uv run pytest -q` + lint — Expected: PASS, clean.
- [ ] **Step 5: Commit** `feat(console): live cameras page`

### Task L4: Live check after the soak (runs together with the admin mockup's Task 4)

- [ ] **Step 1:** `docker compose --profile demo up -d --build` (plus `notify` if it was up); wait until healthy.
- [ ] **Step 2:** `SITEWATCH_STACK=1 uv run --env-file .env pytest -m stack tests/stack -v` — Expected: same pass/skip as before.
- [ ] **Step 3:** Open `/live` logged in: all 4 demo cameras show pictures within 5 s, ages stay under 4 s while the page is open; trigger a scenario → its tile shows ALERT; close the page → agent drops to the idle pace (site-agent log / request rate).
- [ ] **Step 4:** Add a stack test `tests/stack/test_live.py` asserting a picture for every demo camera is served within 10 s of the first operator fetch; commit `test(stack): live pictures reach the console`.
