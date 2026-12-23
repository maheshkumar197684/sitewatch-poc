"""`sitewatch-agent` entrypoint: builds a SiteAgent from env and runs MQTT + worker threads.

Env: MQTT_HOST (mosquitto), MQTT_PORT (1883), MQTT_USER, MQTT_PASSWORD, FRIGATE_URL,
CENTRAL_URL, SITE_API_KEYS (JSON {site_id: key}), SITES_DIR (config/sites), TEMPLATES_DIR
(config/rules/templates), OUTBOX_DB, DEMO_SITE_TIME ("HH:MM", optional), LOG_LEVEL (INFO).
Secrets (MQTT_PASSWORD, API keys) are never logged; URLs are logged redacted.
"""

import json
import logging
import os
import re
import signal
import sys
import threading
from collections.abc import Callable, Mapping
from datetime import time
from pathlib import Path
from typing import Any, cast

import httpx
import paho.mqtt.client as mqtt
import watchfiles
from paho.mqtt.enums import CallbackAPIVersion
from paho.mqtt.reasoncodes import ReasonCode

from sitewatch.clock import Clock, DemoClock, SystemClock
from sitewatch.logging_utils import redact_url, setup_logging
from sitewatch.site_agent.agent import TOPICS, SiteAgent
from sitewatch.site_agent.central_client import CentralClient, Forwarder
from sitewatch.site_agent.config import ConfigError, load_sites
from sitewatch.site_agent.frigate_api import FrigateMedia
from sitewatch.site_agent.live_relay import LiveRelay
from sitewatch.site_agent.outbox import Outbox

__all__ = ["SiteAgent", "build_agent_from_env", "build_live_relay_from_env", "main"]

log = logging.getLogger(__name__)

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_API_KEYS_HELP = 'SITE_API_KEYS must be a JSON object of site_id to API key, e.g. {"site-a": "..."}'


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ValueError(f"{name} must be set")
    return value


def _parse_demo_time(raw: str) -> time:
    match = _TIME_RE.match(raw.strip())
    try:
        if match is None:
            raise ValueError
        return time(int(match.group(1)), int(match.group(2)))
    except ValueError:
        raise ValueError(f"DEMO_SITE_TIME must be HH:MM (e.g. 23:00), got {raw!r}") from None


def _parse_api_keys(raw: str) -> dict[str, str]:
    try:
        data: object = json.loads(raw)
    except ValueError:
        raise ValueError(_API_KEYS_HELP) from None
    if not isinstance(data, dict):
        raise ValueError(_API_KEYS_HELP)
    keys: dict[str, str] = {}
    for site_id, key in cast(dict[Any, Any], data).items():
        if not isinstance(site_id, str) or not isinstance(key, str) or not key.strip():
            raise ValueError(f"{_API_KEYS_HELP}; the entry for {str(site_id)[:64]!r} is invalid")
        keys[site_id] = key
    return keys


def build_agent_from_env(env: Mapping[str, str], http: httpx.Client) -> tuple[SiteAgent, Forwarder]:
    """Build the agent and its forwarder. Raises ValueError/ConfigError with a clear message."""
    frigate_url = _required(env, "FRIGATE_URL")
    central_url = _required(env, "CENTRAL_URL")
    outbox_db = Path(_required(env, "OUTBOX_DB"))
    sites_dir = Path(env.get("SITES_DIR") or "config/sites")
    templates_dir = Path(env.get("TEMPLATES_DIR") or "config/rules/templates")
    api_keys = _parse_api_keys(env.get("SITE_API_KEYS") or "{}")
    demo_raw = (env.get("DEMO_SITE_TIME") or "").strip()
    demo_time = _parse_demo_time(demo_raw) if demo_raw else None

    sites = load_sites(sites_dir, templates_dir)
    clocks: dict[str, Clock] = {
        site_id: DemoClock(site.tz, demo_time) if demo_time is not None else SystemClock()
        for site_id, site in sites.items()
    }
    if demo_time is not None:
        log.info("demo mode: every site starts at %s site-local time", demo_time.strftime("%H:%M"))

    clients: dict[str, CentralClient] = {}
    for site_id in sites:
        key = api_keys.get(site_id)
        if key is None:
            log.error("no API key for site %s in SITE_API_KEYS; its items stay pending", site_id)
            continue
        clients[site_id] = CentralClient(central_url, site_id, key, http)
    for site_id in sorted(set(api_keys) - set(sites)):
        log.warning("SITE_API_KEYS has a key for unknown site %s; ignored", site_id[:64])

    outbox = Outbox(outbox_db)
    agent = SiteAgent(
        sites,
        clocks,
        outbox,
        FrigateMedia(frigate_url, http),
        sites_dir=sites_dir,
        templates_dir=templates_dir,
    )
    log.info(
        "site agent for %s; frigate %s, central %s",
        sorted(sites),
        redact_url(frigate_url),
        redact_url(central_url),
    )
    return agent, Forwarder(outbox, clients, SystemClock())


_LIVE_OFF = frozenset({"0", "false", "no", "off"})
_LIVE_ON = frozenset({"1", "true", "yes", "on"})


def _positive_float(env: Mapping[str, str], name: str, default: str) -> float:
    raw = (env.get(name) or default).strip()
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a positive number of seconds, got {raw!r}") from None
    if not 0 < value < float("inf"):
        raise ValueError(f"{name} must be a positive number of seconds, got {raw!r}")
    return value


def build_live_relay_from_env(
    env: Mapping[str, str], agent: SiteAgent, live_http: httpx.Client
) -> LiveRelay | None:
    """Build the live picture relay, or None when live pictures are off or mis-set.

    A typo in a live setting disables live only (logged as an error); it must never stop the
    agent, which also does incident detection.
    """
    enabled = (env.get("LIVE_ENABLED") or "1").strip()
    if enabled.lower() in _LIVE_OFF:
        log.info("live pictures disabled (LIVE_ENABLED=%s)", enabled)
        return None
    if enabled.lower() not in _LIVE_ON:
        log.warning("LIVE_ENABLED=%r not recognised; treating it as enabled", enabled)
    try:
        interval = _positive_float(env, "LIVE_INTERVAL_S", "2")
        idle = _positive_float(env, "LIVE_IDLE_INTERVAL_S", "30")
    except ValueError as exc:
        log.error("live pictures disabled, the agent keeps running: %s", exc)
        return None
    return LiveRelay(
        lambda: agent.sites,
        _parse_api_keys(env.get("SITE_API_KEYS") or "{}"),
        _required(env, "CENTRAL_URL"),
        FrigateMedia(_required(env, "FRIGATE_URL"), live_http).latest_frame,
        live_http,
        SystemClock(),
        interval,
        idle,
    )


def _make_mqtt_client(env: Mapping[str, str], agent: SiteAgent) -> mqtt.Client:
    client = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2)
    user = env.get("MQTT_USER")
    if user:
        client.username_pw_set(user, env.get("MQTT_PASSWORD") or None)

    def on_connect(c: mqtt.Client, _u: object, _f: object, reason: ReasonCode, _p: object) -> None:
        if reason.is_failure:
            log.error("MQTT connect refused: %s", reason)
            return
        log.info("MQTT connected; subscribing to %s", ", ".join(TOPICS))
        c.subscribe([(topic, 0) for topic in TOPICS])

    def on_disconnect(
        _c: mqtt.Client, _u: object, _f: object, reason: ReasonCode, _p: object
    ) -> None:
        log.warning("MQTT disconnected (%s); reconnecting with backoff", reason)

    def on_message(_c: mqtt.Client, _u: object, msg: mqtt.MQTTMessage) -> None:
        agent.handle_message(msg.topic, bytes(msg.payload))

    def on_connect_fail(_c: mqtt.Client, _u: object) -> None:
        log.warning("MQTT connection failed; retrying with backoff")

    client.on_connect = on_connect
    client.on_connect_fail = on_connect_fail
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    return client


def _every(interval_s: float, stop: threading.Event, name: str, fn: Callable[[], object]) -> None:
    def run() -> None:
        while not stop.wait(interval_s):
            try:
                fn()
            except Exception:
                log.exception("%s failed", name)

    threading.Thread(target=run, name=name, daemon=True).start()


def _watch_config(agent: SiteAgent, dirs: list[Path], stop: threading.Event) -> None:
    def run() -> None:
        try:
            for _changes in watchfiles.watch(*dirs, stop_event=stop):
                log.info("config change detected; reloading")
                agent.reload()
        except Exception:
            log.exception("config watcher stopped; hot reload disabled until restart")

    threading.Thread(target=run, name="config-watcher", daemon=True).start()


def main() -> None:
    env = os.environ
    setup_logging(env.get("LOG_LEVEL", "INFO"))
    http = httpx.Client()
    live_http = httpx.Client(timeout=httpx.Timeout(5.0, connect=2.0))
    try:
        agent, forwarder = build_agent_from_env(env, http)
        relay = build_live_relay_from_env(env, agent, live_http)
        port = int(env.get("MQTT_PORT") or "1883")
    except (ValueError, ConfigError) as exc:
        log.error("cannot start site agent: %s", exc)
        http.close()
        live_http.close()
        sys.exit(2)

    stop = threading.Event()

    def request_stop(signum: int, _frame: object) -> None:
        log.info("signal %d received; shutting down", signum)
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    host = env.get("MQTT_HOST") or "mosquitto"
    client = _make_mqtt_client(env, agent)
    log.info("connecting to MQTT %s:%d", host, port)
    client.connect_async(host, port, keepalive=30)
    client.loop_start()
    _every(1.0, stop, "ticker", agent.tick)
    _every(1.0, stop, "forwarder", forwarder.run_once)
    threading.Thread(
        target=agent.run_media_worker, args=(stop,), name="media-worker", daemon=True
    ).start()
    relay_thread: threading.Thread | None = None
    if relay is not None:
        relay_thread = threading.Thread(
            target=relay.run, args=(stop,), name="live-relay", daemon=True
        )
        relay_thread.start()
    dirs = [Path(env.get("SITES_DIR") or "config/sites")]
    dirs.append(Path(env.get("TEMPLATES_DIR") or "config/rules/templates"))
    _watch_config(agent, dirs, stop)
    try:
        while not stop.wait(1.0):
            pass
    finally:
        client.loop_stop()
        client.disconnect()
        http.close()
        if relay_thread is not None:
            relay_thread.join(
                timeout=2.0
            )  # let a request in flight finish before its client closes
        live_http.close()
        log.info("site agent stopped")
