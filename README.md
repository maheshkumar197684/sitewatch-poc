# SiteWatch

Proof of concept for AI-assisted CCTV monitoring: a site agent turns Frigate
detections into incidents and forwards them to a central operator console.

## Setup

```
uv sync
uv run pytest
```

## Pinned versions

- Python 3.12
- uv 0.14
- Frigate image `ghcr.io/blakeblackshear/frigate:0.18.4`
- `eclipse-mosquitto:2.0.23`, `bluenviron/mediamtx:1.23.0-ffmpeg`, `python:3.12.16-slim-trixie`,
  `ghcr.io/astral-sh/uv:0.14.0`, `ollama/ollama:0.40.25` (profile `enrich`),
  `binwiederhier/ntfy:v2.38.4` (profile `notify`)

## Guard console UI

Server-rendered pages (`/`, `/noise`, `/results`, `/audit`, `/next-phase`, `/login`) in
`src/sitewatch/console/{web.py,templates,static}`. Plain CSS and plain JavaScript with the
browser's `EventSource`: no third-party front-end assets are vendored (no htmx), no CDN, no
external fonts. Every response carries `Content-Security-Policy: default-src 'self'` (plus
`frame-ancestors 'none'`, `base-uri 'none'`, `form-action 'self'`).

```
uv run playwright install chromium                     # once; e2e tests skip without it
uv run pytest tests/e2e -v                             # real-browser UI tests (run by default too)
uv run python -m tests.e2e.capture_screens <out-dir>   # 1920x1080 screenshots with demo data
```

## Demo stack (Docker Compose)

```
copy .env.example .env                                  # fill in secrets (see comments)
uv run sitewatch new-site-key <site_id>                 # per site -> SITE_API_KEYS
uv run sitewatch-sim synth --out C:/cctv-data/clips     # placeholder clips until footage exists
docker compose --profile demo up -d --build
$env:SITEWATCH_STACK=1; uv run pytest -m stack -v
```

Console: http://127.0.0.1:8080. Frigate UI: https://127.0.0.1:8971 (user `admin`; the first
start prints its password in `docker compose logs frigate`). Footage: `simulator/footage/README.md`.

Phone push for ALERTs (self-hosted ntfy, profile `notify`, phone over Tailscale): `docs/demo-push.md`.
`docker compose --profile demo --profile notify up -d`, then
`uv run --env-file .env sitewatch push-test`. Stack tests: `uv run --env-file .env pytest -m stack`.

AI descriptions (optional, profile `enrich`): a local Ollama vision model, default
`qwen3-vl:2b-instruct` (Apache-2.0), describes REVIEW/ALERT snapshots; never delays an alert;
~95 s per image on this laptop's CPU. Model licence check, setup and timings: `docs/demo-enrich.md`.
