"""Helpers for the live-stack tests (`SITEWATCH_STACK=1 uv run pytest -m stack`)."""

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from sitewatch.console.settings import bind_class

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


NTFY_SERVICE = "ntfy"
NTFY_PORT = 2586


def port_violations(out: str, allow_cleartext_lan: bool = False) -> list[str]:
    """Published ports that break the "localhost only" rule, as 'service ip:port'.

    The single documented exception (R37/R40/R41) is the ntfy service (profile notify): it may
    publish exactly port 2586 on a loopback or Tailscale (100.64.0.0/10) address; a LAN address
    only when NTFY_ALLOW_CLEARTEXT_LAN is set; never a wildcard. The same bind_class() rule the
    console and the ntfy entrypoint enforce. Whether ntfy requires a login is checked live.
    """
    bad: list[str] = []
    for record in compose_ps_records(out):
        service = str(record.get("Service", ""))
        for pub in record.get("Publishers") or []:
            port = pub.get("PublishedPort")
            if not port:
                continue
            ip = str(pub.get("URL", ""))
            if ip == "127.0.0.1":
                continue
            if service == NTFY_SERVICE and port == NTFY_PORT:
                kind = bind_class(ip)
                if kind in ("loopback", "tailscale") or (kind == "lan" and allow_cleartext_lan):
                    continue
            bad.append(f"{service} {ip}:{port}")
    return bad


def service_running(out: str, service: str) -> bool:
    return any(
        r.get("Service") == service and r.get("State") == "running" for r in compose_ps_records(out)
    )


def assert_ntfy_refuses_anonymous(base_url: str, topic: str | None = None) -> None:
    """ntfy must answer 401/403 to an anonymous subscribe and publish (deny-all)."""
    topic = topic or os.environ.get("NTFY_TOPIC") or "sitewatch-probe"
    with httpx.Client(base_url=base_url, timeout=10) as client:
        sub = client.get(f"/{topic}/json", params={"poll": "1"})
        pub = client.post(f"/{topic}", content=b"anonymous probe")
    assert sub.status_code in (401, 403), f"anonymous subscribe: HTTP {sub.status_code}"
    assert pub.status_code in (401, 403), f"anonymous publish: HTTP {pub.status_code}"


def compose_ps() -> str:
    return subprocess.run(
        ["docker", "compose", "ps", "--format", "json"],
        capture_output=True,
        text=True,
        cwd=REPO,
        check=True,
    ).stdout


def operator_password() -> str:
    if os.environ.get("SITEWATCH_OPERATOR_PASSWORD"):
        return os.environ["SITEWATCH_OPERATOR_PASSWORD"]
    data_dir = Path(os.environ.get("SITEWATCH_DATA_DIR", "C:/cctv-data"))
    return (data_dir / "operator-password.txt").read_text(encoding="utf-8").strip()


def play_commands(clip: str) -> tuple[list[str], list[str], list[str]]:
    """docker compose commands for a one-off playback: stop the loop, play once, restart."""
    compose = ["docker", "compose", "--profile", "demo"]
    return (
        [*compose, "stop", "sim"],
        [*compose, "run", "--rm", "--no-deps", "sim", "sitewatch-sim", "run", "--clip", clip],
        [*compose, "start", "sim"],
    )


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
        """Publish one manifest clip once. The looping sim is stopped first: MediaMTX lets a new
        publisher take over a path, so the loop and the one-off would keep kicking each other
        out. The sim is started again even if playback fails."""
        stop, play, start = play_commands(clip)
        subprocess.run(stop, cwd=REPO, check=True)
        try:
            subprocess.run(play, cwd=REPO, check=True)
        finally:
            subprocess.run(start, cwd=REPO, check=True)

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
