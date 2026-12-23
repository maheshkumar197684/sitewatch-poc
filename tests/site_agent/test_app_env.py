"""build_agent_from_env: env parsing for the sitewatch-agent entrypoint (no broker)."""

import logging
from collections.abc import Iterator
from datetime import time
from pathlib import Path

import httpx
import pytest

from sitewatch.clock import DemoClock, SystemClock
from sitewatch.site_agent.app import build_agent_from_env, build_live_relay_from_env


@pytest.fixture
def http() -> Iterator[httpx.Client]:
    with httpx.Client() as client:
        yield client


def env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "FRIGATE_URL": "http://frigate:5000",
        "CENTRAL_URL": "http://central:8080",
        "SITES_DIR": "config/sites",
        "TEMPLATES_DIR": "config/rules/templates",
        "OUTBOX_DB": str(tmp_path / "outbox.db"),
        "SITE_API_KEYS": '{"construction-b": "k1", "warehouse-a": "k2", '
        '"retail-c": "k3", "care-d": "k4"}',
        **extra,
    }


def test_builds_agent_with_system_clocks(tmp_path: Path, http: httpx.Client) -> None:
    agent, _forwarder = build_agent_from_env(env(tmp_path), http)
    assert set(agent.sites) == {"construction-b", "warehouse-a", "retail-c", "care-d"}
    assert all(isinstance(c, SystemClock) for c in agent.clocks.values())
    assert (tmp_path / "outbox.db").exists()


def test_demo_site_time_gives_each_site_a_demo_clock_in_its_tz(
    tmp_path: Path, http: httpx.Client
) -> None:
    agent, _ = build_agent_from_env(env(tmp_path, DEMO_SITE_TIME="23:00"), http)
    for site_id, site in agent.sites.items():
        clock = agent.clocks[site_id]
        assert isinstance(clock, DemoClock)
        local = clock.now().astimezone(site.tz).time()
        assert time(22, 59) <= local <= time(23, 1), site_id


@pytest.mark.parametrize("value", ["25:00", "late", "23"])
def test_bad_demo_site_time_is_a_clear_error(
    tmp_path: Path, http: httpx.Client, value: str
) -> None:
    with pytest.raises(ValueError, match="DEMO_SITE_TIME"):
        build_agent_from_env(env(tmp_path, DEMO_SITE_TIME=value), http)


@pytest.mark.parametrize(
    "value", ["site-a=s3cret", '["s3cret"]', '{"a": 1, "b": "s3cret"}', '{"a": ""}']
)
def test_bad_site_api_keys_is_a_clear_error(tmp_path: Path, http: httpx.Client, value: str) -> None:
    with pytest.raises(ValueError, match="SITE_API_KEYS") as exc_info:
        build_agent_from_env(env(tmp_path, SITE_API_KEYS=value), http)
    assert "s3cret" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None  # no chained parser error echoing the value


def test_site_without_key_logs_error_without_secrets(
    tmp_path: Path, http: httpx.Client, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        build_agent_from_env(env(tmp_path, SITE_API_KEYS='{"construction-b": "s3cret"}'), http)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("warehouse-a" in m for m in errors)
    assert "s3cret" not in caplog.text


def test_missing_required_env_is_a_clear_error(tmp_path: Path, http: httpx.Client) -> None:
    values = env(tmp_path)
    del values["CENTRAL_URL"]
    with pytest.raises(ValueError, match="CENTRAL_URL"):
        build_agent_from_env(values, http)


def test_app_live_disabled(tmp_path: Path, http: httpx.Client) -> None:
    agent, _ = build_agent_from_env(env(tmp_path), http)
    assert build_live_relay_from_env(env(tmp_path, LIVE_ENABLED="0"), agent, http) is None


def test_app_live_defaults_and_invalid_numbers(tmp_path: Path, http: httpx.Client) -> None:
    agent, _ = build_agent_from_env(env(tmp_path), http)
    relay = build_live_relay_from_env(env(tmp_path), agent, http)
    assert relay is not None
    assert relay._fast.total_seconds() == 2  # pyright: ignore[reportPrivateUsage]
    assert relay._idle.total_seconds() == 30  # pyright: ignore[reportPrivateUsage]
    assert relay is not None


def test_app_live_invalid_numbers_disable_live_only(
    tmp_path: Path, http: httpx.Client, caplog: pytest.LogCaptureFixture
) -> None:
    agent, _ = build_agent_from_env(env(tmp_path), http)
    for name in ("LIVE_INTERVAL_S", "LIVE_IDLE_INTERVAL_S"):
        for bad in ("soon", "0", "-1", "nan"):
            caplog.clear()
            with caplog.at_level(logging.ERROR):
                assert build_live_relay_from_env(env(tmp_path, **{name: bad}), agent, http) is None
            assert name in caplog.text  # the error names the variable; the agent keeps running


@pytest.mark.parametrize("off", ["0", "false", "FALSE", "No", "off", " Off "])
def test_app_live_disabled_spellings(tmp_path: Path, http: httpx.Client, off: str) -> None:
    agent, _ = build_agent_from_env(env(tmp_path), http)
    assert build_live_relay_from_env(env(tmp_path, LIVE_ENABLED=off), agent, http) is None


@pytest.mark.parametrize("on", ["1", "true", "yes", "on", ""])
def test_app_live_enabled_spellings(tmp_path: Path, http: httpx.Client, on: str) -> None:
    agent, _ = build_agent_from_env(env(tmp_path), http)
    assert build_live_relay_from_env(env(tmp_path, LIVE_ENABLED=on), agent, http) is not None


def test_app_live_unrecognised_enabled_value_warns_and_stays_on(
    tmp_path: Path, http: httpx.Client, caplog: pytest.LogCaptureFixture
) -> None:
    agent, _ = build_agent_from_env(env(tmp_path), http)
    with caplog.at_level(logging.WARNING):
        relay = build_live_relay_from_env(env(tmp_path, LIVE_ENABLED="maybe"), agent, http)
    assert relay is not None
    assert "LIVE_ENABLED" in caplog.text and "maybe" in caplog.text
