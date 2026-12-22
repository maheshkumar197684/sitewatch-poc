"""A real console app (in-process) plus fake Ollama transports for the enricher tests."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.settings import ConsoleSettings
from sitewatch.enricher.app import EnricherSettings
from tests.conftest import FakeClock, valid_incident_kwargs

_FAST = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
SITE_KEY = "warehouse-a.enricher-test-site-key"
ENRICHER_KEY = "enricher-test-service-key-" + "x" * 17  # 43 chars, as generated
MODEL = "qwen3-vl:2b-instruct"
JPEG = b"\xff\xd8\xff\xe0" + b"snapshot-bytes" * 8


class FakeConsole:
    """The real console app behind a TestClient, with site-agent style seeding."""

    def __init__(self, root: Path) -> None:
        sites = root / "sites.yaml"
        sites.write_text(
            "sites:\n  - site_id: warehouse-a\n    name: A\n    site_type: warehouse\n"
            f"    timezone: UTC\n    key_hash: '{_FAST.hash(SITE_KEY)}'\n",
            encoding="utf-8",
        )
        settings = ConsoleSettings(
            data_dir=root / "data",
            sites_file=sites,
            session_secret="enricher-session-secret-0123456789-abcdefghijk",
            operator_user="op",
            operator_password_hash=_FAST.hash("pw"),
            enricher_key_hash=_FAST.hash(ENRICHER_KEY),
        )
        self.clock = FakeClock(datetime(2026, 12, 21, 23, 0, tzinfo=UTC))
        self.app = create_app(settings, self.clock)
        self.client = TestClient(self.app)
        self.repo = self.app.state.repo
        self._seq = 0

    def add(self, iid: str, verdict: str = "ALERT", snapshot: bool = True, minute: int = 0) -> None:
        self._seq += 1
        kw = valid_incident_kwargs(
            incident_id=iid,
            site_id="warehouse-a",
            camera=f"cam{self._seq}",
            verdict=verdict,
            started_at=datetime(2026, 12, 21, 23, minute, tzinfo=UTC),
        )
        body = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}
        hdr = {"X-Site-Key": SITE_KEY}
        r = self.client.put(f"/api/v1/ingest/incidents/{iid}", json=body, headers=hdr)
        assert r.status_code == 200, r.text
        if snapshot:
            r = self.client.put(
                f"/api/v1/ingest/incidents/{iid}/snapshot",
                content=JPEG + iid.encode(),
                headers={**hdr, "Content-Type": "image/jpeg"},
            )
            assert r.status_code == 200, r.text

    def description(self, iid: str) -> str | None:
        return self.repo.get_incident(iid).description


class FakeOllama:
    """Records /api/generate calls; `respond` decides what each call returns."""

    def __init__(self, respond: Callable[[dict[str, Any]], httpx.Response]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.models = [MODEL]
        self._respond = respond

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.models]})
        assert request.url.path == "/api/generate"
        body = json.loads(request.content)
        self.calls.append(body)
        return self._respond(body)

    def client(self) -> httpx.Client:
        return httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(self.handler))


@pytest.fixture
def fake_console(tmp_path: Path) -> FakeConsole:
    return FakeConsole(tmp_path)


@pytest.fixture
def fake_ollama() -> FakeOllama:
    text = "One person walks along the fence. The gate is open. Nothing else moves."
    return FakeOllama(lambda _b: httpx.Response(200, json={"response": text, "done": True}))


@pytest.fixture
def slow_ollama() -> FakeOllama:
    def timeout(_b: dict[str, Any]) -> httpx.Response:
        raise httpx.ReadTimeout("model too slow")

    return FakeOllama(timeout)


@pytest.fixture
def enricher_settings() -> EnricherSettings:
    return EnricherSettings(
        console_url="http://testserver",
        key=ENRICHER_KEY,
        ollama_url="http://ollama",
        model=MODEL,
        timeout_s=1.0,
        retry_backoff_s=0.0,
    )
