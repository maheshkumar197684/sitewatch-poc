# Live video page — design

Date: 2026-12-23. Status: user-approved ("yes, go ahead with the live video page"; "based on the site").

## Intent and why

For the customer demo the user wants real, smooth live video of every camera inside the console, chosen per site — not only the 2-second refreshing pictures of the Live cameras page.

## Goals

- A **Live video** console page: pick a site, see that site's cameras as playing video (~1–2 s delay), each tile labelled and highlighted red/amber while the camera has an open ALERT/REVIEW; click to enlarge.
- Same video Frigate watches, for clips and the iPhone alike, with no browser plugin or extra viewer app.
- Operator login only; viewing audited; the console never stores video.

## Non-goals

- Audio, PTZ, playback/scrubbing, recording from the console.
- Making the video path work across the internet in this build (a real site needs the encrypted tunnel to its site box; documented, not built).
- Replacing the Live cameras page (it stays for slow links and 20+ camera sites).

## Anti-goals

- Video crossing sites (a site's page or URL showing another site's camera).
- Video reachable without operator login, or unaudited.
- A runaway number of upstream streams (each open tile is one upstream connection).
- Any recognition wording; any change to detection, rules or verdicts.

## Approach (decided)

Use the video relay already inside Frigate (go2rtc). Measured on the running stack: Frigate's go2rtc API listens on port 1984 inside the Frigate container, is reachable from the console container at `http://frigate:1984` (`/api/streams` answered `{}`), and is not published to the host. Frigate's own nginx does not expose go2rtc's MP4 stream, so the console talks to port 1984 directly over the compose network.

- Frigate profile configs get a `go2rtc: streams:` entry per camera, named exactly like the camera:
  demo/demo-phone read the same source as detection (`rtsp://mediamtx:8554/<camera>`; the phone camera uses the phone URL variable), live uses the camera URL variables. Credentials only via Frigate's `{FRIGATE_*}` environment substitution, never literal.
- The console proxies `GET {VIDEO_RELAY_URL}/api/stream.mp4?src=<camera>` (fragmented MP4, H.264 — the demo clips are H.264 Main 640x360) to the browser as a same-origin stream; the page uses a plain `<video>` element (CSP `default-src 'self'` covers it).
- Rejected: Frigate's own UI (different look, separate login, CSP); WebRTC from MediaMTX (UDP/ICE through Docker on Windows, more moving parts); a separate relay container (duplicates what Frigate ships).

## How it works

**Console**
- Setting `VIDEO_RELAY_URL` (env `SITEWATCH_VIDEO_RELAY_URL`, compose default `http://frigate:1984`; empty → page shows "Live video is not configured" and the route returns 503).
- `GET /api/v1/video/{site_id}/{camera}.mp4` (operator):
  - camera name `^[A-Za-z0-9_-]{1,64}$`; the camera must belong to that site according to the site's latest heartbeat cameras, else 404 (site isolation);
  - audit `live_video` once per (operator, site) per 5 minutes, fail closed exactly like the live-picture audit (no mark unless the write committed; on failure 503, no video);
  - at most `VIDEO_MAX_STREAMS = 8` concurrent proxied streams per console → 429 beyond;
  - streams the upstream body with `Content-Type: video/mp4`, `Cache-Control: no-store`; nothing written to disk; the upstream connection is closed when the browser disconnects; upstream unreachable / non-200 → 502.
- These requests are kept out of the access log like the live routes.

**Page `/video`** (nav "Live video", after "Live cameras")
- Header note: `Live video from the site's cameras, about 1–2 seconds behind. Not recorded here.`
- Site picker (each site; default the first site with cameras; no "All sites" — the page is per site as asked). The selected site is kept in the URL hash so a reload keeps it.
- Tiles: `<video muted autoplay playsinline>`; at most 4 playing at once (browser connection budget, with SSE and the camera list); further tiles show a `Play` button that stops the oldest playing tile.
- States: `Connecting…`, `Video unavailable — showing live picture` (falls back to the Live cameras picture of that camera), `Camera offline`.
- ALERT/REVIEW highlight and badge from `GET /api/v1/live/cameras`, refreshed like the Live cameras page.
- Click / Enter enlarges; Escape closes and returns focus. Leaving the page or switching site stops all videos (no background streams).

**Docs**: runbook talking point (smooth video on the laptop; at a customer it needs the site tunnel; 4 at a time); README line; `.env.example` documents `SITEWATCH_VIDEO_RELAY_URL`.

## Controller calls (the user may correct)

- Per-site page without "All sites" (the user said "based on the site").
- 4 playing tiles per page, 8 streams per console, 5-minute audit window (same as live pictures).
- Rollout and the first real check need a Frigate restart, so they wait for the 24 h soak to end; code and tests run now.

## Left to the builder

- Tile layout, the enlarged view, exact retry/back-off for a failed stream (bounded, no tight loop).
