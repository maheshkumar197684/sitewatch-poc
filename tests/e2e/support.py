"""Live console server + real-ingest seeding shared by the e2e tests and the screenshot script."""

import itertools
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from argon2 import PasswordHasher
from fastapi import FastAPI

from sitewatch.console.app import create_app
from sitewatch.console.settings import ConsoleSettings
from tests.conftest import FakeClock

SESSION_SECRET = "e2e-session-secret-0123456789-abcdefghijklmnop"
OPERATOR_USER = "guard"
OPERATOR_PASSWORD = "correct-horse-e2e"
ENRICHER_KEY = "e2e-enricher-service-key-" + "x" * 18  # 43 chars, as generated
# Mirrors config/console/sites.example.yaml. care-d has no key, so it never sends heartbeats.
SITES = [
    ("warehouse-a", "Warehouse A", "warehouse", "America/Chicago"),
    ("construction-b", "Construction B", "construction", "America/Denver"),
    ("retail-c", "Retail C", "retail", "America/New_York"),
    ("care-d", "Care D", "care", "America/Los_Angeles"),
]
KEYED = ("warehouse-a", "construction-b", "retail-c")
# 23:40 in Chicago: after hours at every demo site.
NOW = datetime(2026, 12, 22, 5, 40, tzinfo=UTC)

_FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


REPO_ROOT = Path(__file__).resolve().parents[2]


def site_key(site: str) -> str:
    return f"{site}.e2e-secret-{site}"


def write_settings(root: Path, setup_sites_dir: Path | None = None) -> ConsoleSettings:
    lines = ["sites:"]
    for sid, name, stype, tz in SITES:
        h = _FAST.hash(site_key(sid)) if sid in KEYED else ""
        lines += [
            f"  - site_id: {sid}",
            f"    name: {name}",
            f"    site_type: {stype}",
            f"    timezone: {tz}",
            f"    key_hash: '{h}'",
        ]
    sites = root / "sites.yaml"
    sites.write_text("\n".join(lines), encoding="utf-8")
    return ConsoleSettings(
        data_dir=root / "data",
        sites_file=sites,
        session_secret=SESSION_SECRET,
        operator_user=OPERATOR_USER,
        operator_password_hash=_FAST.hash(OPERATOR_PASSWORD),
        enricher_key_hash=_FAST.hash(ENRICHER_KEY),
        setup_sites_dir=setup_sites_dir or REPO_ROOT / "config" / "sites",
        setup_templates_dir=REPO_ROOT / "config" / "rules" / "templates",
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class LiveServer:
    url: str
    app: FastAPI
    clock: FakeClock


@contextmanager
def live_server(root: Path, setup_sites_dir: Path | None = None) -> Iterator[LiveServer]:
    clock = FakeClock(NOW)
    app = create_app(write_settings(root, setup_sites_dir), clock)
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("console did not start")
        time.sleep(0.02)
    try:
        yield LiveServer(f"http://127.0.0.1:{port}", app, clock)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        app.state.repo.close()


class Ingest:
    """Talks to the console exactly like a site agent does (real ingest API + site keys)."""

    def __init__(self, base_url: str, clock: FakeClock) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=10)
        self._clock = clock
        self._ids = itertools.count(1)
        self._seq: dict[str, int] = {}
        self.step_s = 0.0  # advance the fake clock before each incident (varied audit times)

    def close(self) -> None:
        self._http.close()

    def _hdr(self, site: str, **extra: str) -> dict[str, str]:
        return {"X-Site-Key": site_key(site), **extra}

    def incident(
        self,
        incident_id: str | None = None,
        *,
        site: str = "construction-b",
        camera: str = "yard",
        verdict: str = "ALERT",
        ago_s: float = 60,
        duration_s: float = 12,
        **over: Any,
    ) -> str:
        if self.step_s:
            self._clock.advance(self.step_s)
        iid = incident_id or f"e2e-{next(self._ids):04d}"
        seq = self._seq.get(iid, 0) + 1
        self._seq[iid] = seq
        started = self._clock.now() - timedelta(seconds=ago_s)
        body: dict[str, Any] = {
            "incident_id": iid,
            "site_id": site,
            "camera": camera,
            "seq": seq,
            "verdict": verdict,
            "priority": "high" if verdict == "ALERT" else "medium",
            "labels": ["person"],
            "top_score": 0.91 if verdict == "ALERT" else 0.62,
            "rule_ids": ["CON-01"] if verdict == "ALERT" else [],
            "reasons": ["person in equipment yard after hours"],
            "frigate_event_ids": [f"evt-{iid}"],
            "started_at": started,
            "updated_at": started + timedelta(seconds=duration_s),
            "ended_at": None,
            "condition_met_at": started + timedelta(seconds=min(duration_s, 5)),
            "demo_time": False,
        }
        body.update(over)
        payload = {k: v.isoformat() if isinstance(v, datetime) else v for k, v in body.items()}
        r = self._http.put(f"/api/v1/ingest/incidents/{iid}", json=payload, headers=self._hdr(site))
        r.raise_for_status()
        return iid

    def heartbeat(
        self,
        site: str,
        cameras: dict[str, str] | None = None,
        config_version: str = "v1",
        config_error: str | None = None,
        skew_s: float = 0,
    ) -> None:
        body = {
            "site_id": site,
            "sent_at": (self._clock.now() + timedelta(seconds=skew_s)).isoformat(),
            "cameras": cameras or {"yard": "online"},
            "config_version": config_version,
            "config_error": config_error,
        }
        self._http.post(
            "/api/v1/ingest/heartbeats", json=body, headers=self._hdr(site)
        ).raise_for_status()

    def motion(self, site: str, camera: str, count: int, every_s: float = 31) -> None:
        now = self._clock.now()
        times = [(now - timedelta(seconds=every_s * (i + 1))).isoformat() for i in range(count)]
        self._http.post(
            "/api/v1/ingest/motion",
            json={"site_id": site, "camera": camera, "trigger_times": times},
            headers=self._hdr(site),
        ).raise_for_status()

    def media(self, iid: str, kind: str, data: bytes, site: str = "construction-b") -> None:
        ctype = "image/jpeg" if kind == "snapshot" else "video/mp4"
        self._http.put(
            f"/api/v1/ingest/incidents/{iid}/{kind}",
            content=data,
            headers=self._hdr(site, **{"Content-Type": ctype}),
        ).raise_for_status()


@dataclass(frozen=True)
class Seeded:
    open_count: int
    alert_ids: list[str]
    review_ids: list[str]
    dismissed_ids: list[str]


def seed(ingest: Ingest) -> Seeded:
    """A small realistic night: three sites online, four open incidents, some noise."""
    ingest.heartbeat("warehouse-a", {"dock": "online", "door": "online"})
    ingest.heartbeat("construction-b", {"yard": "online", "gate": "online"})
    ingest.heartbeat("retail-c", {"entrance": "online"})
    alerts = [
        ingest.incident(site="construction-b", camera="yard", verdict="ALERT", ago_s=120),
        ingest.incident(
            site="warehouse-a",
            camera="door",
            verdict="ALERT",
            ago_s=600,
            rule_ids=["WH-01"],
            reasons=["person at door after hours"],
            top_score=0.88,
        ),
    ]
    reviews = [
        ingest.incident(
            site="retail-c",
            camera="entrance",
            verdict="REVIEW",
            ago_s=300,
            reasons=["possible person, low confidence"],
            duration_s=3,
        ),
        ingest.incident(
            site="warehouse-a",
            camera="dock",
            verdict="REVIEW",
            ago_s=900,
            reasons=["person, no matching rule"],
        ),
    ]
    dismissed = [
        ingest.incident(
            site="construction-b",
            camera="gate",
            verdict="DISMISSED",
            ago_s=1500,
            labels=["bird"],
            reasons=["Bird"],
            top_score=0.7,
        ),
        ingest.incident(
            site="retail-c",
            camera="entrance",
            verdict="DISMISSED",
            ago_s=2400,
            labels=["car"],
            reasons=["Car parked, not in a monitored zone"],
            top_score=0.81,
        ),
    ]
    ingest.motion("construction-b", "yard", 40)
    ingest.motion("construction-b", "gate", 25)
    ingest.motion("warehouse-a", "dock", 30)
    ingest.motion("retail-c", "entrance", 18)
    return Seeded(len(alerts) + len(reviews), alerts, reviews, dismissed)
