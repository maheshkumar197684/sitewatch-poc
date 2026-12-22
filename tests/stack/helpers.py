"""Helpers for the live-stack tests (`SITEWATCH_STACK=1 uv run pytest -m stack`)."""

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

REPO = Path(__file__).resolve().parents[2]
CONSOLE_URL = os.environ.get("SITEWATCH_CONSOLE_URL", "http://127.0.0.1:8080")


def compose_ps_records(out: str) -> list[dict[str, Any]]:
    """`docker compose ps --format json` prints a JSON array or one object per line."""
    text = out.strip()
    if not text:
        return []
    if text.startswith("["):
        return list(json.loads(text))
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def published_ports(out: str) -> list[str]:
    """Every host-published port as 'ip:port' (unpublished/exposed-only ports skipped)."""
    ports: list[str] = []
    for record in compose_ps_records(out):
        for pub in record.get("Publishers") or []:
            if pub.get("PublishedPort"):
                ports.append(f"{pub.get('URL', '')}:{pub['PublishedPort']}")
    return ports


def operator_password() -> str:
    if os.environ.get("SITEWATCH_OPERATOR_PASSWORD"):
        return os.environ["SITEWATCH_OPERATOR_PASSWORD"]
    data_dir = Path(os.environ.get("SITEWATCH_DATA_DIR", "C:/cctv-data"))
    return (data_dir / "operator-password.txt").read_text(encoding="utf-8").strip()


class Stack:
    """A logged-in operator session against the running console, plus sim playback."""

    def __init__(self, client: httpx.Client, clips_dir: Path) -> None:
        self.client = client
        self.clips_dir = clips_dir

    def sites(self) -> list[dict[str, Any]]:
        resp = self.client.get("/api/v1/sites")
        resp.raise_for_status()
        return list(resp.json())

    def play(self, clip: str) -> None:
        """Publish one manifest clip once from the sim container (replaces the looping publisher
        on that camera's MediaMTX path while it plays)."""
        subprocess.run(
            ["docker", "compose", "exec", "-T", "sim", "sitewatch-sim", "run", "--clip", clip],
            cwd=REPO,
            check=True,
        )

    def wait_for_incident(self, camera: str, verdict: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            resp = self.client.get("/api/v1/incidents", params={"verdict": verdict})
            resp.raise_for_status()
            for inc in resp.json():
                if inc.get("camera") == camera:
                    return dict(inc)
            time.sleep(2)
        raise AssertionError(f"no {verdict} incident for {camera} within {timeout}s")
