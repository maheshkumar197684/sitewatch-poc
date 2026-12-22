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
  `ghcr.io/astral-sh/uv:0.14.0`, `ollama/ollama:0.40.25` (profile `enrich`)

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
