"""Access-log filter: live traffic must not bury real warnings."""

import logging

from sitewatch.console.app import LiveAccessFilter


def _access(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", path, "1.1", 200), None,
    )  # fmt: skip


def test_filter_drops_live_paths_and_keeps_others() -> None:
    f = LiveAccessFilter()
    assert not f.filter(_access("/api/v1/ingest/live/demand"))
    assert not f.filter(_access("/api/v1/ingest/live/cam1"))
    assert not f.filter(_access("/api/v1/live/cameras"))
    assert not f.filter(_access("/api/v1/live/site-a/cam1.jpg?t=123"))
    assert f.filter(_access("/api/v1/incidents"))
    assert f.filter(_access("/api/v1/ingest/heartbeats"))
    assert f.filter(_access("/live"))  # the page itself stays logged
    other = logging.LogRecord("sitewatch.x", logging.WARNING, "", 0, "careful", None, None)
    assert f.filter(other)
