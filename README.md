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
