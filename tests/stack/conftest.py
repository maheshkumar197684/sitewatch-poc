import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.stack.helpers import CONSOLE_URL, Stack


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
        data_dir = Path(os.environ.get("SITEWATCH_DATA_DIR", "C:/cctv-data"))
        stack = Stack(client, data_dir / "clips")
        stack.login()
        yield stack
