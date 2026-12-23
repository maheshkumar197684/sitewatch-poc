# Live cameras view — design

Date: 2026-12-23. Status: draft for user approval.

## Intent and why

The user wants the customer demo to show the camera feeds inside the console, next to the
alerts, instead of sending people to the Frigate UI. Asked how the picture should reach the
console, the user chose "refreshing pictures through the site box": the option that works the
same way at a real customer, where the console is off-site and the cameras are on the customer's
network.

## Goals

- A **Live cameras** page in the console: a grid of every camera, grouped by site, each tile a
  picture refreshed about every 2 seconds, with camera and site name and "updated N s ago".
- A tile is highlighted while that camera has an open ALERT (and shows REVIEW more softly);
  clicking a tile shows it large.
- Pictures travel from the site agent to the console over the existing authenticated site link
  (`X-Site-Key`), so it works when the console is in the cloud.
- Pictures are sent quickly only while someone is watching; otherwise the agent sends a slow
  keep-fresh picture per camera.
- Works for sites with many cameras (20+): a site filter, tiles scroll, no sideways page scroll.

## Non-goals

- Smooth full-motion video, audio, PTZ control, playback/scrubbing (recordings stay in Frigate).
- Live pictures in the phone push (ntfy) or in the admin mockup.
- Storing live pictures: they are never written to disk or the database.

## Anti-goals (failure even if it works)

- Live frames queued in the store-and-forward outbox (a backlog would replay stale pictures and
  crowd out incidents). Live frames are best-effort and dropped on failure.
- Live traffic delaying incident delivery or heartbeats.
- A picture from one site shown under another site, or reachable without operator login.
- A stale picture that looks current: age is always shown, and an old picture is greyed out.
- Any face, plate or identity feature; any wording implying the system recognises people.

## Constraints (from the project)

- CSP `default-src 'self'`: images come from the console's own origin; no inline scripts.
- Operator routes behind the existing session (`require_operator`); ingest behind `require_site`.
- Camera names validated (`^[A-Za-z0-9_-]{1,64}$`); JPEG magic checked; size capped (reuse
  `SNAPSHOT_MAX`).
- All times UTC-aware; console clock used for ages.
- Secrets only in `.env`; no RTSP URLs logged (`redact_url`).
- Ruff, ruff format, pyright strict; no new runtime dependencies.
- Bandwidth on this laptop: 4 cameras at one picture per 2 s is a few hundred KB/s locally.

## Approaches (chosen by the user)

1. **Refreshing pictures through the site box** (chosen): the agent fetches Frigate's latest
   frame per camera and pushes it to the console; the console keeps the newest one in memory
   and the page refreshes it. Works off-site, light on bandwidth, ~0.5 fps.
2. Smooth WebRTC video: needs a separate media path from each site to each viewer; most setup
   and bandwidth. Possible later upgrade.
3. Console reads Frigate directly: only works with everything on one machine; would demo
   something that does not ship.

## How it works

**Site agent — `LiveRelay`** (new module, own thread, separate from the outbox and Forwarder):
- For each site it serves, it knows that site's cameras (site config).
- It fetches `GET {FRIGATE_URL}/api/{camera}/latest.jpg?h=360` (Frigate's newest frame, scaled
  to 360 px high), checks it is a JPEG and sends it with
  `PUT {console}/api/v1/ingest/live/{camera}` (`X-Site-Key`, `image/jpeg`), short timeout.
- Pace: every `LIVE_INTERVAL_S` (default 2) for a site whose console says someone is watching;
  otherwise one picture per camera every `LIVE_IDLE_INTERVAL_S` (default 30). The console's
  reply to each picture carries `{"watching": true|false}`; while idle the agent also asks
  `GET /api/v1/ingest/live/demand` every `LIVE_INTERVAL_S` (tiny request) so a new viewer gets
  fast pictures within about 2 s.
- Failures (Frigate or console down, 4xx/5xx) are logged at most once a minute per site and
  skipped; nothing is retried or queued. `LIVE_ENABLED=0` turns the relay off.

**Console**:
- `PUT /api/v1/ingest/live/{camera}` (site auth): validates name, JPEG and size; accepts only a
  camera listed in that site's latest heartbeat; keeps `(site_id, camera) -> (jpeg, received_at)`
  in memory, newest wins. Replies `{"watching": bool}`.
- `GET /api/v1/ingest/live/demand` (site auth): `{"watching": bool}` for that site.
- "Watching" = an operator fetched a picture or the camera list of that site in the last 10 s.
- `GET /api/v1/live/cameras` (operator): every known camera from heartbeats, grouped by site,
  with online/offline, picture age in seconds (or null), and the open incident verdict per
  camera (ALERT > REVIEW > none). Fetching it marks all its sites as watched.
- `GET /api/v1/live/{site_id}/{camera}.jpg` (operator): the newest picture, `Cache-Control:
  no-store`; 404 if none. Marks that site watched.
- Pictures older than 60 s are dropped from memory.
- Opening the page writes one audit entry (`live view opened`) per page load.

**Page `/live`** (nav item "Live cameras", between Console and Noise vs alerts):
- Header note: "Live pictures, refreshed about every 2 seconds. Not recorded here."
- Site filter (All sites / each site). Tiles in a responsive grid, ~4 per row at 1920 px.
- Each tile: picture (refreshes every 2 s with a cache-busting query), camera and site name,
  age ("updated 3 s ago"); after 10 s without a new picture the tile is greyed with "No recent
  picture"; no picture at all: "No live picture yet"; camera offline: "Camera offline".
- Open ALERT on the camera: red frame and "ALERT" badge linking to the incident; REVIEW: amber.
  Updated from the existing `/api/v1/stream` server-sent events plus the camera list poll.
- Click or Enter on a tile opens it large in-page; Escape closes. Keyboard reachable.

## Decided by the user

- Option 1, refreshing pictures through the site box ("go with refreshing pictures through the
  site box").

## Controller calls (the user may correct)

- 2 s fast / 30 s idle pace; 10 s "watching" window; 60 s picture expiry; 360 px height.
- Audit one entry per page load (privacy: who looked at live cameras is recorded).
- Rollout waits for the 24 h soak to finish; build and tests can run now.

## Left to the builder

- Grid CSS and tile layout details; the large-view overlay; exact log throttling.

## Builder-check answers (controller calls)

1. **Which cameras are accepted.** The console accepts a picture for any validly named camera of the authenticated site; it does not wait for a heartbeat (heartbeats travel through the outbox and can lag). The page's camera list is the union of the site's latest heartbeat cameras and cameras that have a live picture. Online/offline comes from the heartbeat only and is shown separately from picture age. To bound memory: at most 64 cameras per site and 512 KB per picture (`LIVE_PICTURE_MAX`); over either limit → 413/429 and the agent skips.
2. **Relay keys and connections.** `LiveRelay` reuses the agent's per-site site keys (`SITE_API_KEYS`) and its site→cameras config, but has its **own** `httpx.Client` (short timeouts: connect 2 s, total 5 s) so live traffic never shares the Forwarder's connections. The site is identified by the key, so the path has no site id. Camera names are already unique within an agent; the console keys pictures by `(site_id, camera)`.
3. **Single console process.** The console runs as one process today (one uvicorn worker); pictures and "watching" state live in a lock-protected in-process store. A multi-process console would need a shared store; out of scope, noted in the README.
4. **Pace with many cameras.** The page refreshes only tiles that are on screen (IntersectionObserver) and belong to the selected site filter, and never has more than 4 picture requests in flight. A site counts as watched when an operator fetched one of its pictures in the last 10 s (the camera list fetch does not mark sites). The relay sends a site's cameras one after another; if a cycle takes longer than the interval, the next cycle starts straight away with no backlog and no parallel burst.
5. **Who may see what.** Every logged-in operator sees every site (there is one operator role today); no per-site scoping.
6. **Audit.** One `live_view_opened` audit entry per page load with actor = operator, `incident_id` null, detail `{}`.
7. **Alert highlight.** The camera list endpoint computes each camera's open verdict from the incidents table (`site_id`, `camera`, open status, highest verdict). SSE events from `/api/v1/stream` only trigger a re-fetch of that list; it is also polled every 10 s.

   *Addendum (fix round 1):* the page-load entry alone could be bypassed by fetching a picture URL directly. The operator picture route also writes a `live_view` audit entry (actor = operator, `incident_id` null, detail `{"site_id": ...}`), at most once per operator and site per 5 minutes (in-memory throttle in `LiveStore`, console clock). `live_view_opened` per page load stays.
