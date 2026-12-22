import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.stack.helpers import CONSOLE_URL, Stack, operator_password


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("SITEWATCH_STACK") == "1":
        return
    skip = pytest.mark.skip(reason="live stack test; set SITEWATCH_STACK=1")
    for item in items:
        if item.get_closest_marker("stack") is not None:
            item.add_marker(skip)


@pytest.fixture
def stack() -> Iterator[Stack]:
    with httpx.Client(base_url=CONSOLE_URL, timeout=10) as client:
        resp = client.post(
            "/login",
            data={
                "user": os.environ.get("SITEWATCH_OPERATOR_USER", "operator"),
                "password": operator_password(),
            },
        )
        assert resp.status_code == 303, f"operator login failed: HTTP {resp.status_code}"
        data_dir = Path(os.environ.get("SITEWATCH_DATA_DIR", "C:/cctv-data"))
        yield Stack(client, data_dir / "clips")
