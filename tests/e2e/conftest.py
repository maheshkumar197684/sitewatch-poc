from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.support import Ingest, LiveServer, Seeded, live_server, seed


def _chromium_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(p.chromium.executable_path).exists()
    except Exception:
        return False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    e2e = [i for i in items if "e2e" in i.keywords]
    if e2e and not _chromium_installed():
        skip = pytest.mark.skip(reason="Chromium missing: run `uv run playwright install chromium`")
        for item in e2e:
            item.add_marker(skip)


@pytest.fixture
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    return {**browser_context_args, "viewport": {"width": 1920, "height": 1080}}


@pytest.fixture
def server(tmp_path: Path) -> Iterator[LiveServer]:
    with live_server(tmp_path) as srv:
        yield srv


@pytest.fixture
def console_url(server: LiveServer) -> str:
    return server.url


@pytest.fixture
def ingest(server: LiveServer) -> Iterator[Ingest]:
    client = Ingest(server.url, server.clock)
    yield client
    client.close()


@pytest.fixture
def seeded(ingest: Ingest) -> Seeded:
    return seed(ingest)


@pytest.fixture
def seeded_offline_with_error(ingest: Ingest, seeded: Seeded) -> Seeded:
    ingest.heartbeat(
        "warehouse-a",
        {"dock": "online", "door": "offline"},
        config_version="v2",
        config_error="rules/warehouse.yaml: unknown zone 'loading_dock'",
    )
    return seeded
