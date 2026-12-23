# Live Video Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A per-site "Live video" console page that plays smooth live video of each of the site's cameras, proxied same-origin from Frigate's built-in go2rtc relay.

**Architecture:** Frigate profile configs declare one go2rtc stream per camera (same name as the camera). The console streams `GET {video_relay_url}/api/stream.mp4?src=<camera>` through an operator-only, site-checked, audited, concurrency-capped route; the `/video` page plays it in `<video>` elements.

**Tech Stack:** FastAPI StreamingResponse + httpx.AsyncClient (already a dependency), Jinja2, vanilla JS, pytest, Playwright.

**Spec:** docs/superpowers/specs/2026-12-23-live-video-design.md

## Global Constraints

- Console never stores video: no file, no DB row, no in-memory buffering beyond the chunk being relayed.
- Operator routes behind `require_operator`; camera name `^[A-Za-z0-9_-]{1,64}$`; a camera must be in that site's latest heartbeat `cameras`, else 404.
- Audit action `live_video`, detail `{"site_id": ...}`, at most once per (operator, site) per 5 minutes; fail closed (mark only after the write commits; failure → 503, no video).
- `VIDEO_MAX_STREAMS = 8` concurrent relayed streams per console → 429 beyond; upstream unreachable / non-200 → 502; not configured (empty URL) → 503.
- Response: `Content-Type: video/mp4`, `Cache-Control: no-store`.
- CSP `default-src 'self'`; DOM built with textContent only; no inline script.
- Credentials only via Frigate `{FRIGATE_*}` substitution; never literal in config, never logged (`redact_url`).
- Exact copy: nav `Live video`; header note `Live video from the site's cameras, about 1–2 seconds behind. Not recorded here.`; states `Connecting…`, `Video unavailable — showing live picture`, `Camera offline`, `Play`, `Live video is not configured`.
- At most 4 videos playing per page; the page opens no SSE stream (connection budget: 4 videos + list poll + one fallback picture = 6).
- UTC-aware times via the injected clock; ruff, ruff format, pyright strict clean; no new runtime dependencies; no recognition wording.
- Soak hard rule until ~2026-12-24 10:55: no docker/compose commands, no stack tests, nothing under C:\cctv-data, ports 8080/8971/2586/8090 untouched.

## Review Focus

1. Browser closes the tab mid-stream → upstream httpx stream closed and the concurrency slot released (test: cancelled generator releases the slot).
2. A camera of site A requested under site B's URL → 404, no upstream call.
3. Upstream accepts then stalls (no bytes) → slot not held forever: read timeout 15 s per chunk ends the stream.
4. Ninth concurrent stream → 429 with no upstream call; slot count never negative after errors.
5. Video element error / stall → tile falls back to the live picture, bounded retry (30 s), no tight loop.

---

### Task V1: Relay config and console video route

**Files:**
- Modify: `config/frigate/demo.yml`, `config/frigate/demo-phone.yml`, `config/frigate/live.yml` (add `go2rtc: streams:`)
- Create: `src/sitewatch/console/video.py`
- Modify: `src/sitewatch/console/settings.py`, `src/sitewatch/console/app.py` (router, client lifecycle, `_QUIET_PATHS` += `/api/v1/video/`)
- Modify: `docker-compose.yml` (console env `SITEWATCH_VIDEO_RELAY_URL: ${SITEWATCH_VIDEO_RELAY_URL:-http://frigate:1984}`), `.env.example`
- Test: `tests/console/test_video.py`, `tests/test_phone_profile.py` (or a new `tests/test_frigate_go2rtc.py`)

**Interfaces:**
- Produces: `ConsoleSettings.video_relay_url: str` (env `SITEWATCH_VIDEO_RELAY_URL`, default `""`); `video.router` with `GET /api/v1/video/{site_id}/{camera}.mp4`; `GET /api/v1/video/config` → `{"enabled": bool}`; `VIDEO_MAX_STREAMS = 8`, `VIDEO_READ_TIMEOUT_S = 15.0`, `VIDEO_CONNECT_TIMEOUT_S = 3.0`.
- Consumes: `LiveStore.audit_needed/audit_done` pattern (reuse a store instance or an equivalent per-(operator, site) mark with the same 5-minute window — keep separate marks from `live_view`), `Repository.list_sites()` (`cameras` dict), `Repository.add_audit`.

- [ ] **Step 1: Failing tests** in `tests/console/test_video.py` using an httpx `MockTransport` for the upstream:
  - `test_streams_upstream_bytes` — 200, `video/mp4`, `no-store`, body equals upstream bytes, upstream URL is `{relay}/api/stream.mp4?src=<camera>`.
  - `test_requires_operator` — 401/redirect without session, no upstream call.
  - `test_camera_of_other_site_is_404` and `test_bad_camera_name_is_404` — no upstream call.
  - `test_audit_once_per_five_minutes` — two requests → one `live_video` row; after `clock.advance(5 min + 1 s)` → two.
  - `test_audit_failure_is_503_and_no_upstream_call`.
  - `test_ninth_stream_is_429` — 8 slots held → 429; `test_slot_released_after_stream_ends_or_errors`.
  - `test_upstream_down_is_502`, `test_upstream_non_200_is_502`, `test_not_configured_is_503`, `test_config_endpoint_reports_enabled`.
  - Config test: each profile yml has `go2rtc.streams` with exactly the camera names of `cameras`, each source either `rtsp://mediamtx:8554/<camera>` or a `{FRIGATE_RTSP_*}` placeholder equal to that camera's detect input; no literal credentials (`@` absent outside placeholders).
- [ ] **Step 2: Run** `uv run pytest tests/console/test_video.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement.** Slot counter under a lock (acquire before the upstream call, release in the generator's `finally`, also when the client disconnects). `httpx.AsyncClient` created at app startup with `Timeout(connect=3, read=15, write=5, pool=3)`, closed on shutdown. Stream with `client.send(req, stream=True)`, yield `aiter_raw()` chunks, `aclose()` in `finally`. Log upstream failures with `redact_url`, at warning, without a traceback.
- [ ] **Step 4: Run** the new tests and `uv run pytest -q` → PASS; ruff, format, pyright clean.
- [ ] **Step 5: Commit** (stage only these files).

### Task V2: `/video` page

**Files:**
- Create: `src/sitewatch/console/templates/video.html`, `src/sitewatch/console/static/js/video.js`
- Modify: `src/sitewatch/console/web.py` (`GET /video`, audit `live_video_opened` per page load like `/live`), `templates/base.html` (nav `Live video` after `Live cameras`), console CSS, `docs/demo-runbook.md` (talking point: smooth video on the laptop; at a customer it needs the site tunnel; 4 at a time; not recorded), `README.md` (one line)
- Test: `tests/e2e/test_video_ui.py`, `tests/console/test_web.py` (page + audit)

**Interfaces:**
- Consumes: V1 routes; `GET /api/v1/live/cameras` (sites → cameras with `status`, `verdict`, `incident_id`); live picture URL `/api/v1/live/{site}/{camera}.jpg` for the fallback.

- [ ] **Step 1: Failing tests.** e2e (video route stubbed with a tiny fragmented MP4 fixture or a route that returns 502):
  - site picker lists the sites; selecting one shows only that site's cameras; hash `#site=<id>` survives reload;
  - first 4 tiles get `<video>` with `src` `/api/v1/video/<site>/<cam>.mp4`, the 5th shows `Play`; pressing `Play` stops the oldest;
  - 502 → tile shows `Video unavailable — showing live picture` and an `<img>` of the live picture; retry not before 30 s;
  - ALERT camera tile has the alert class and badge linking `/#incident=<id>`;
  - offline camera shows `Camera offline` and requests no video;
  - `{"enabled": false}` → `Live video is not configured`, no video requests;
  - switching site or leaving removes every `<video>` src (no background streams);
  - Enter enlarges, Escape closes and returns focus.
  - web test: `/video` requires login and writes one `live_video_opened` audit row.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** page and JS (no SSE; list poll 2 s with 5 s abort like live.js; textContent only).
- [ ] **Step 4: Run** focused tests, then full `uv run pytest -q`, ruff, format, pyright → clean.
- [ ] **Step 5: Commit.**

### Task V3: Live check (after the soak; with mockup Task 4 and live L4)

- [ ] Recreate the stack with the new Frigate profile and console; confirm `http://frigate:1984/api/streams` lists all four cameras.
- [ ] Open `/video` for each site; video plays within 3 s; measured delay vs. the source clock ≤ 2 s.
- [ ] Add `tests/stack/test_video.py`: `/api/v1/video/<site>/<cam>.mp4` returns `video/mp4` bytes within 5 s for each demo camera.
- [ ] Capture a screenshot with `capture_screens.py`.
