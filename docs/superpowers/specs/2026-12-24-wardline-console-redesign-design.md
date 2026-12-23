# Wardline console redesign — design

Date: 2026-12-23. Status: decisions made in conversation; awaiting approval of this document.

## Intent and why

The product will be sold in the US under the name **Wardline** as a monitoring service. The console must look like a mature commercial product a US business pays for — "not AI built". Its screenshots also feed the catalogue, deck and training guides (separate design: `2026-12-24-wardline-documents-design.md`), so it is redesigned first.

## Decisions (user)

- Name **Wardline** (user chose from Wardline / Corvane / Sentrova; web search found no security company using it — trademark clearance is the user's step, see Constraints).
- Visual direction **C · Navy frame**: deep navy left side menu around a light work area; alerts marked by a colored left edge (red ALERT, amber REVIEW).
- Audience: US businesses; sold self-monitored and fully monitored (the user's monitoring center uses the same console).
- **Two console looks**, switchable: **Navy frame** (light, default) and **Control room** (direction A: dark graphite, square corners, one amber accent, red only for alerts) — the user's choice instead of a plain dark mode.

## Goals

- Every console page (Console/Alerts, Live cameras, Live video, Audit, Results, Noise, Next phase mockup, Login) in the Navy frame style with the Wardline wordmark.
- Two looks, **Navy frame** and **Control room**: one switch in the side menu ("Look: Navy frame / Control room"), remembered per browser (localStorage), default Navy frame; the wall-screen guard view stays readable at 1080p from a distance in both. Both looks share the same layout (side menu + work area) — my call: one structure keeps every test and screen identical and only the theme tokens change. Control room: graphite `#0e1114` background, `#161b20` panels, hairlines `#22282e`, amber `#e8a33c` for selection and focus, 0 px radius, uppercase small labels.
- US conventions on screen: 12-hour times (`11:02 PM`), `MM/DD/YYYY` dates, US spelling ("color", "license plate").
- One typeface, self-hosted: **IBM Plex Sans** (SIL Open Font License, commercial use allowed) plus IBM Plex Mono for ids; woff2 files served from `/static/fonts/` (CSP `default-src 'self'` unchanged).

## What "not AI built" means here (the checklist reviewers apply)

No gradients, glows, glassmorphism, drop-shadow stacks, emoji, sparkle/robot icons, pill-shaped everything, purple/indigo accents, or centered hero text in the app. Instead: a restrained palette (navy `#0f2238`, work area `#eef1f5`, white panels, one blue for links/focus, red only for ALERT, amber only for REVIEW, green only for "online"); 4 px radius max; 1 px hairlines; consistent 4/8 px spacing scale; tabular figures for times and counts; real labels instead of decorative icons; sentence-case headings; aligned, dense tables like operations software.

## Non-goals

- No change to behavior, routes, APIs, verdict logic or data. Element ids, roles and visible copy that tests rely on stay, except brand strings (`SiteWatch` → `Wardline`) and the time/date format.
- No renaming inside the code, package names, env vars, compose services or repo (`sitewatch` stays internal).
- No logo artwork beyond a typographic wordmark.

## Anti-goals

- Anything that slows the guard: alert red must stay the most visible thing on the screen in both modes; no animation beyond the existing alert pulse.
- Lowering contrast below WCAG AA (4.5:1 text, 3:1 large text/UI).
- External fonts, CDNs or tracking.

## Constraints

- CSP `default-src 'self'`, no inline script/style; DOM via textContent; existing e2e tests pass (update only brand/time-format assertions).
- Times are rendered from UTC with the site's timezone as today; only the display format changes.
- Trademark: the user checks "Wardline" at tmsearch.uspto.gov (classes 9, 42, 45) and the .com domain before printing.

## Approaches considered

1. **Restyle in place** (chosen, my call): new `app.css` tokens and layout, shared `base.html` side menu, light edits per template. Keeps every test and route; smallest risk.
2. Rewrite pages with a component framework — rejected: build step, new dependencies, retests everything, no user benefit.
3. Theme only colors — rejected: keeps the current top bar layout, not the chosen Navy frame.

## How it works

- `base.html`: left side menu (wordmark, nav: Alerts, Live cameras, Live video, Audit, Results, Next phase; bottom: dark-mode toggle, signed-in user, Sign out); main area with page header (title, site filter where the page has one).
- `app.css`: CSS custom properties for both modes (`[data-look="control-room"]`), the token set above, IBM Plex @font-face.
- A tiny `theme.js` (external file) applies the stored mode before paint to avoid a flash.
- Shared time formatting helper in JS and a Jinja filter for 12-hour US format.
- Screenshots: `tests/e2e/capture_screens.py` re-run produces Navy frame and Control room captures of every page.

## Left to the builder

Exact spacing, column widths, icon-free empty states, focus-ring style, print stylesheet (none needed).

## Builder-check answers (my calls unless marked)

1. **Status strip:** the work area gets a slim page-header strip (page title left; right: Tonight counter `#noise-header`, DEMO TIME badge `#demo-time`, Push state) on every page. Ids and data-testids unchanged. The side menu holds only wordmark, nav, look switch, user and Sign out.
2. **Nav:** Alerts (the `/` page, formerly "Console"; title "Alerts"), Live cameras, Live video (new item, page from the live-video plan), Noise vs alerts, Audit, Results, Next phase. Routes unchanged; tests keyed on the old "Console" text are updated as brand/copy changes.
3. **Default look:** today's console is dark; every color token is replaced. Default is Navy frame (the user's primary choice); the choice is remembered per browser, so a wall screen is switched to Control room once and stays. Both looks are verified at 1080p.
4. **Switch:** a two-state button in the side menu, label `Look: Navy frame` / `Look: Control room`, `aria-pressed`. `static/js/theme.js` is loaded in `<head>` without `defer` (external, CSP-safe) on every page including Login.
5. **Amber clash (Control room):** amber is used only for the active-nav marker and the REVIEW state; keyboard focus rings are white (`#f1f3f5`, 2 px) in Control room and blue in Navy frame. REVIEW and ALERT always carry their text label (never color alone). ALERT red is the only filled saturated color on any screen.
6. **Time format reach:** every displayed time and date (Jinja, JS-rendered rows, Audit, Results, Next phase mockup) uses one helper pair (JS + Jinja filter) on top of the existing site-timezone logic. Exports, API JSON, ids and media filenames keep ISO/UTC unchanged. Tests asserting 24-hour display strings are updated.
7. **Next phase mockup:** fully restyled to the same tokens and components (it is part of customer demos), not only inheriting colors.
8. **Rename reach:** every customer-visible string: `<title>`, favicon (a plain "W" monogram on navy), aria-labels, login page, push notification text (`Wardline · ALERT · …`), runbook and README product name. The old brand-mark SVG is removed; the wordmark is typographic. Code, env vars, services and repo names stay `sitewatch`.
