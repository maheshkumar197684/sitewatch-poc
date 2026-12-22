"""Helpers for the live-stack tests (`SITEWATCH_STACK=1 uv run pytest -m stack`)."""

import json
import os
import re
import subprocess
import time
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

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


COMPOSE = ["docker", "compose"]
PAUSE_CONTAINER = "sitewatch-sim-pause"
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env_file(text: str) -> dict[str, str]:
    """The subset of compose's .env syntax this repo uses: KEY=value, 'literal', "quoted",
    full-line comments and ` #` comments after unquoted values."""
    env: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ENV_LINE.match(line)
        if match is None:
            continue
        key, raw = match.groups()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
            value = raw[1:-1]
        else:
            value = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        env[key] = value
    return env


def read_env_file(path: Path = REPO / ".env") -> dict[str, str]:
    return parse_env_file(path.read_text(encoding="utf-8")) if path.is_file() else {}


_SECRET_NAMES = (
    "MQTT_PASSWORD",
    "SITEWATCH_SESSION_SECRET",
    "SITEWATCH_OPERATOR_PASSWORD",
    "NTFY_PUBLISHER_PASSWORD",
    "NTFY_PUBLISHER_TOKEN",
    "NTFY_PHONE_PASSWORD",
    "NTFY_TOPIC",  # the topic name is an access secret for the phone app
    "ENRICHER_KEY",
)


def secret_values(env: Mapping[str, str]) -> dict[str, str]:
    """Every secret value in `env`, keyed by a NAME that is safe to print (never the value).

    Covers the plain secrets, each site key inside SITE_API_KEYS, and the password (and the full
    URL) of each FRIGATE_RTSP_* camera URL that carries credentials."""
    found: dict[str, str] = {}
    for name in _SECRET_NAMES:
        if env.get(name):
            found[name] = env[name]
    try:
        keys: object = json.loads(env.get("SITE_API_KEYS") or "{}")
    except ValueError:
        keys = {}
    if isinstance(keys, dict):
        for site, key in cast(dict[Any, Any], keys).items():
            if isinstance(key, str) and key:
                found[f"SITE_API_KEYS[{site}]"] = key
    for name, value in env.items():
        if not name.startswith("FRIGATE_RTSP_") or not value:
            continue
        try:
            parts = urlsplit(value)
        except ValueError:
            continue
        if parts.password:
            found[f"{name} (password)"] = parts.password
            found[f"{name} (full URL)"] = value
    return found


def leaked_secret_names(text: str, secrets: Mapping[str, str]) -> list[str]:
    """Names of the secrets whose value appears in `text` (values are never returned)."""
    return sorted(name for name, value in secrets.items() if value and value in text)


def compose(*args: str, check: bool = True, input_bytes: bytes | None = None) -> str:
    done = subprocess.run(
        [*COMPOSE, *args], cwd=REPO, capture_output=True, input=input_bytes, check=check
    )
    return done.stdout.decode("utf-8", errors="replace")


def all_logs() -> str:
    """Logs of every container of the project, every profile, stopped ones included."""
    out = subprocess.run(
        [*COMPOSE, "--profile", "*", "logs", "--no-color", "--timestamps"],
        cwd=REPO,
        capture_output=True,
        check=True,
    )
    return (out.stdout + out.stderr).decode("utf-8", errors="replace")


def mosquitto_publish(topic: str, payload: bytes) -> None:
    """Publish one MQTT message from inside the broker container. The credentials come from
    the 0600 options file the mosquitto entrypoint writes: no password on any command line."""
    compose(
        "exec",
        "-T",
        "mosquitto",
        "sh",
        "-c",
        'XDG_CONFIG_HOME=/mosquitto/run/client mosquitto_pub -h 127.0.0.1 -t "$0" -s',
        topic,
        input_bytes=payload,
    )


def frigate_event(
    event_type: str,
    event_id: str,
    camera: str,
    zones: list[str],
    start_time: float,
    *,
    label: str = "person",
    score: float = 0.91,
    end_time: float | None = None,
) -> bytes:
    """A `frigate/events` message shaped like Frigate's (the fields the adapter reads)."""
    after = {
        "id": event_id,
        "camera": camera,
        "label": label,
        "score": score,
        "top_score": score,
        "current_zones": zones,
        "entered_zones": zones,
        "false_positive": False,
        "start_time": start_time,
        "end_time": end_time,
        "has_snapshot": False,
        "has_clip": False,
        "stationary": False,
    }
    return json.dumps({"type": event_type, "before": after, "after": after}).encode()


def outbox_counts() -> tuple[int | None, int | None]:
    """(pending, dead_letter) of the running site agent's outbox."""
    from sitewatch.sim.soak import AGENT_SERVICE, containers, docker_runner, outbox_counts

    found = containers(docker_runner)
    return outbox_counts(docker_runner, found.get(AGENT_SERVICE))


class Stack:
    """A logged-in operator session against the running console, plus sim playback."""

    def __init__(self, client: httpx.Client, clips_dir: Path) -> None:
        self.client = client
        self.clips_dir = clips_dir

    @cached_property
    def env(self) -> dict[str, str]:
        """The repo's .env (secrets included: never print values)."""
        return read_env_file()

    def login(self) -> None:
        """(Re)log in: a console restart ends every session."""
        resp = self.client.post(
            "/login",
            data={
                "user": os.environ.get("SITEWATCH_OPERATOR_USER", "operator"),
                "password": operator_password(),
            },
        )
        assert resp.status_code == 303, f"operator login failed: HTTP {resp.status_code}"

    def stop(self, service: str) -> None:
        compose("stop", service)

    def start(self, service: str) -> None:
        compose("start", service)

    def wait_healthy(self, service: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for r in compose_ps_records(compose_ps()):
                if r.get("Service") == service and r.get("Health") == "healthy":
                    return
            time.sleep(2)
        raise AssertionError(f"{service} not healthy within {timeout}s")

    def pause_stream(self, camera: str) -> None:
        """Stop publishing one camera: the looping sim is replaced by a one-off loop that skips
        it (MediaMTX then has no source for that path and Frigate loses the stream)."""
        skip = {c for c in self.env.get("SIM_SKIP_CAMERAS", "").split(",") if c.strip()}
        skip.add(camera)
        compose("--profile", "demo", "stop", "sim")
        subprocess.run(["docker", "rm", "-f", PAUSE_CONTAINER], capture_output=True, check=False)
        compose(
            "--profile",
            "demo",
            "run",
            "-d",
            "--rm",
            "--no-deps",
            "--name",
            PAUSE_CONTAINER,
            "sim",
            "sitewatch-sim",
            "run",
            "--loop",
            "--rtsp",
            "rtsp://mediamtx:8554",
            "--skip-cameras",
            ",".join(sorted(skip)),
        )

    def resume_stream(self, _camera: str) -> None:
        """Back to the normal looping sim (every camera)."""
        subprocess.run(["docker", "rm", "-f", PAUSE_CONTAINER], capture_output=True, check=False)
        compose("--profile", "demo", "start", "sim")

    def site(self, site_id: str) -> dict[str, Any] | None:
        return next((s for s in self.sites() if s.get("site_id") == site_id), None)

    def wait_site_camera(self, site_id: str, camera: str, state: str, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            site = self.site(site_id)
            if site is not None and (site.get("cameras") or {}).get(camera) == state:
                return True
            time.sleep(3)
        return False

    def all_logs(self) -> str:
        return all_logs()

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

    def wait_for_incident(
        self, camera: str, verdict: str, timeout: float, event_id: str | None = None
    ) -> dict[str, Any]:
        """The newest `verdict` incident on `camera` (containing Frigate event `event_id`, if
        given). Transient errors (console still starting) are retried until the timeout."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                resp = self.client.get("/api/v1/incidents", params={"verdict": verdict})
            except httpx.TransportError:
                resp = None
            if resp is not None and resp.status_code == 401:
                try:
                    self.login()
                except (httpx.TransportError, AssertionError):
                    time.sleep(2)
                continue
            if resp is not None and resp.status_code == 200:
                for inc in resp.json():
                    if inc.get("camera") != camera:
                        continue
                    if event_id is None or event_id in (inc.get("frigate_event_ids") or []):
                        return dict(inc)
            time.sleep(2)
        raise AssertionError(f"no {verdict} incident for {camera} within {timeout}s")
