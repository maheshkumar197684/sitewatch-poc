# Wardline Console Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restyle every console page as Wardline in two switchable looks (Navy frame, Control room) with US time formats, without changing behavior.

**Architecture:** Restyle in place: new CSS tokens and layout in `app.css`, a shared side menu and status strip in `base.html`, a blocking external `theme.js` that applies the stored look before paint, one time-format helper pair (JS + Jinja filter). Routes, APIs and element ids stay.

**Tech Stack:** Jinja2, plain CSS, vanilla JS, IBM Plex Sans/Mono woff2 (SIL OFL 1.1), pytest + Playwright.

**Spec:** docs/superpowers/specs/2026-12-24-wardline-console-redesign-design.md (including its builder-check answers)

## Global Constraints

- CSP `default-src 'self'` unchanged; no inline script or style; DOM via textContent; no external fonts/CDNs.
- Looks: `Navy frame` (default) and `Control room`, switch label `Look: Navy frame` / `Look: Control room`, `aria-pressed`, stored in localStorage key `wardline.look`, applied as `<html data-look="control-room">` (absent = Navy frame).
- Navy frame tokens: side menu `#0f2238`, work area `#eef1f5`, panels `#ffffff`, text `#1b2430`, muted `#5d6978`, link/focus blue `#1f5fbf`, ALERT `#c62828`, REVIEW `#d98e04`, online `#2e7d32`. Control room: background `#0e1114`, panels `#161b20`, hairlines `#22282e`, text `#e6e9ec`, amber `#e8a33c` (active-nav marker and REVIEW only), focus ring `#f1f3f5` 2 px, ALERT `#c8372d`, radius 0. Navy frame radius ≤ 4 px.
- WCAG AA contrast (4.5:1 text, 3:1 UI) in both looks; ALERT is the only filled saturated color; ALERT/REVIEW always show their word.
- "Not AI built" checklist (spec): no gradients, glows, glassmorphism, shadow stacks, emoji, sparkle/robot icons, pills everywhere, purple/indigo, centered hero text; sentence-case headings; tabular figures for times/counts.
- Nav order and text: Alerts, Live cameras, Live video, Noise vs alerts, Audit, Results, Next phase. Routes unchanged.
- Times: 12-hour `h:mm AM/PM` (seconds `h:mm:ss AM/PM` where seconds are shown today) plus zone abbreviation as today; dates `MM/DD/YYYY`. API JSON, exports, ids, filenames stay ISO/UTC.
- Brand: every customer-visible `SiteWatch` → `Wardline` (titles, aria-labels, login, favicon "W" monogram, push titles `Wardline · ALERT · <site> · <camera>`, test push `Wardline test`). Code/env/service names stay `sitewatch`.
- Element ids and data-testids unchanged; tests change only for brand, nav text, time format.
- Soak rule until resolved: no docker/compose, no stack tests, nothing under C:\cctv-data, ports 8080/8971/2586/8090 untouched.

## Review Focus

1. Stored look is garbage or localStorage throws (private mode) → page renders in Navy frame, no error, switch still works for the session.
2. First paint in Control room shows no light flash (theme.js runs before CSS paint) — test: attribute present on `<html>` before DOMContentLoaded.
3. Wall screen at 1080p: an ALERT row is visible without scrolling in both looks with 20 queued incidents.
4. Midnight and noon times: `12:00 AM` / `12:00 PM`, not `0:00` / `12:00` ambiguous — test both.
5. Long site/camera names (64 chars) do not break the side menu or status strip at 1366 px width.

---

### Task R1: Brand, looks and shell

**Files:**
- Create: `src/sitewatch/console/static/fonts/` (IBM Plex Sans 400/500/600/700 and Plex Mono 400 woff2, plus `OFL.txt`), `src/sitewatch/console/static/js/theme.js`
- Modify: `static/css/app.css` (tokens for both looks, @font-face, side menu, status strip, base components), `templates/base.html`, `templates/login.html`, `static/img/favicon.svg`, `static/js/common.js` (look switch), `src/sitewatch/console/notify.py` (push titles/body brand only)
- Test: `tests/e2e/test_console_ui.py` (brand/nav updates), new `tests/e2e/test_looks.py`, `tests/console/test_notify.py` (brand strings)

**Interfaces:**
- Produces: `data-look` attribute contract; CSS custom properties `--bg --panel --line --text --muted --accent --focus --alert --review --ok --radius` used by all later tasks; status strip container `#status-strip` holding `#noise-header`, `#demo-time`, push state; `window.Wardline.look.get(): "navy"|"control-room"` and `.set(v)`.

- [ ] **Step 1: Failing tests** — `test_looks.py`: default has no `data-look`; clicking the switch sets `data-look="control-room"`, `aria-pressed="true"`, label `Look: Control room`, survives reload; invalid stored value → Navy frame; `localStorage` throwing → Navy frame, no console error; `<html>` has the attribute before `DOMContentLoaded` (Review Focus 2); login page honors the stored look; nav link texts exactly as Global Constraints; `<title>` ends `· Wardline`; no element text contains `SiteWatch`; fonts load from `/static/fonts/` (no external requests); 64-char site name does not overflow at 1366×768 (Review Focus 5). Notify test: push title `Wardline · ALERT · <site> · <camera>`.
- [ ] **Step 2: Run** `uv run pytest tests/e2e/test_looks.py tests/console/test_notify.py -q` → FAIL.
- [ ] **Step 3: Implement.** Download Plex woff2 from the official IBM/plex GitHub release (OFL) into `static/fonts/` with `OFL.txt`. `theme.js` is loaded in `<head>` without `defer` before the stylesheet link.
- [ ] **Step 4: Run** focused tests, then full `uv run pytest -q`, ruff, ruff format --check, pyright → clean.
- [ ] **Step 5: Commit.**

### Task R2: Pages and US time format

**Files:**
- Modify: `templates/console.html`, `live.html`, `video.html` (from the live-video plan), `audit.html`, `results.html`, `noise.html`; `static/js/console.js`, `live.js`, `video.js`; `src/sitewatch/console/web.py` (Jinja filter registration); CSS page sections
- Create: `src/sitewatch/console/timefmt.py` (`us_time(dt: datetime, tz: str | None, seconds: bool = False) -> str`, `us_date(dt: datetime, tz: str | None) -> str`), JS helpers in `common.js` (`Wardline.time.format(iso, tz, seconds)`, `Wardline.time.date(iso, tz)`)
- Test: `tests/console/test_timefmt.py`, e2e updates for time strings, `tests/e2e/test_looks.py` additions

**Interfaces:**
- Consumes: R1 tokens and shell.
- Produces: the two helper pairs, used by R3 mockup.

- [ ] **Step 1: Failing tests** — `test_timefmt.py`: `us_time(2026-12-24T05:00:00Z, "America/Chicago") == "11:00 PM CST"`, midnight `12:00 AM`, noon `12:00 PM`, seconds variant `11:00:05 PM CST`, `tz=None` → UTC labelled `UTC`; `us_date` → `12/23/2026` for that instant in Chicago. e2e: queue row, incident detail, audit row and results show 12-hour times; ALERT row visible without scrolling at 1920×1080 with 20 incidents in both looks (Review Focus 3); every page passes an axe-style contrast check implemented as computed-color ratio asserts for body text, muted text and badges in both looks (≥4.5 / ≥3).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** page restyles on the R1 tokens (alert rows with 3 px colored left edge, dense aligned tables, sentence-case headings, tabular-nums) and switch all displayed times to the helpers.
- [ ] **Step 4: Run** focused then full suite, ruff, format, pyright → clean.
- [ ] **Step 5: Commit.**

### Task R3: Next phase mockup restyle

**Files:**
- Modify: `templates/next_phase.html`, `static/js/next_phase.js`, `static/js/mockup/*.js` (class names only where needed), CSS mockup section
- Test: existing mockup e2e tests (brand/time updates only), `tests/e2e/test_looks.py` (mockup in both looks)

**Interfaces:**
- Consumes: R1 tokens, R2 time helpers.

- [ ] **Step 1: Failing tests** — mockup tabs render in both looks with no element using a color outside the token set (assert computed colors of buttons, inputs, tables, badges are token values); no `SiteWatch` text; displayed times 12-hour.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the full restyle (forms, tables, zone canvas, Find cameras flow) on shared components.
- [ ] **Step 4: Run** focused then full suite, ruff, format, pyright → clean.
- [ ] **Step 5: Commit.**

### Task R4: Screenshots and docs rename

**Files:**
- Modify: `tests/e2e/capture_screens.py` (every page in both looks: `<page>-navy.png`, `<page>-control-room.png`), `README.md`, `docs/demo-runbook.md` (product name Wardline, nav names, look switch talking point)
- Create: `docs/wardline/screens/` (committed PNG output of capture_screens)

- [ ] **Step 1:** Extend capture_screens; run `uv run python -m tests.e2e.capture_screens docs/wardline/screens` (seeded data, no docker) → PNGs for login, alerts (+ new alert, false alarm, escalated), live cameras, live video, noise, results, audit, next-phase tabs, in both looks.
- [ ] **Step 2:** Controller reviews every PNG against the "not AI built" checklist; defects go back as findings.
- [ ] **Step 3:** Docs rename; full suite → clean.
- [ ] **Step 4: Commit** (PNG files are allowed; no mp4).
