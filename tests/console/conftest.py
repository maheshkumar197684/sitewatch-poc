from datetime import UTC, datetime
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.db import Repository
from sitewatch.console.settings import ConsoleSettings
from tests.conftest import FakeClock

SESSION_SECRET = "test-session-secret-0123456789-abcdefghijklmnop"
OPERATOR_PASSWORD = "correct-horse"
SITES = ["warehouse-a", "construction-b", "retail-c", "care-d"]
START = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def keys() -> dict[str, str]:
    return {s: f"{s}.secret-{s}" for s in SITES}


@pytest.fixture(scope="session")
def key_hashes(keys: dict[str, str]) -> dict[str, str]:
    ph = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    return {s: ph.hash(k) for s, k in keys.items()}


@pytest.fixture(scope="session")
def operator_hash() -> str:
    return PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(OPERATOR_PASSWORD)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(START)


@pytest.fixture
def settings(tmp_path: Path, key_hashes: dict[str, str], operator_hash: str) -> ConsoleSettings:
    lines = ["sites:"]
    for s in SITES:
        h = "" if s == "care-d" else key_hashes[s]
        lines += [
            f"  - site_id: {s}",
            f"    name: {s}",
            "    site_type: warehouse",
            "    timezone: UTC",
            f"    key_hash: '{h}'",
        ]
    sites = tmp_path / "sites.yaml"
    sites.write_text("\n".join(lines), encoding="utf-8")
    return ConsoleSettings(
        data_dir=tmp_path / "data",
        sites_file=sites,
        session_secret=SESSION_SECRET,
        operator_user="op",
        operator_password_hash=operator_hash,
    )


@pytest.fixture
def app(settings: ConsoleSettings, clock: FakeClock) -> FastAPI:
    return create_app(settings, clock)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def repo(app: FastAPI) -> Repository:
    return app.state.repo


@pytest.fixture
def hdr(keys: dict[str, str]):
    def make(site: str) -> dict[str, str]:
        return {"X-Site-Key": keys[site]}

    return make
