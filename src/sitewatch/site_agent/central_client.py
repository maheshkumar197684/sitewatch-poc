"""Forwards outbox items to the central console's ingest API."""

import logging
import re
import sqlite3
from collections.abc import Mapping
from urllib.parse import quote

import httpx

from sitewatch.clock import Clock
from sitewatch.logging_utils import redact_url
from sitewatch.site_agent.outbox import Outbox, OutboxItem

log = logging.getLogger(__name__)


class CentralUnavailable(Exception):
    """Central unreachable or erroring; retry later."""


class CentralRejected(Exception):
    """Central permanently refused the item (4xx other than 409)."""

    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class CentralClient:
    def __init__(self, base_url: str, site_id: str, api_key: str, http: httpx.Client) -> None:
        self._base = base_url.rstrip("/")
        self.site_id = site_id
        self._api_key = api_key
        self._http = http

    def _route(self, item: OutboxItem) -> tuple[str, str]:
        base = f"{self._base}/api/v1/ingest"
        key = ""
        if item.kind in ("incident", "snapshot", "clip"):
            if not _KEY_RE.match(item.key):
                raise CentralRejected(f"invalid incident key for {item.kind}")
            key = quote(item.key, safe="")
        match item.kind:
            case "incident":
                return "PUT", f"{base}/incidents/{key}"
            case "snapshot":
                return "PUT", f"{base}/incidents/{key}/snapshot"
            case "clip":
                return "PUT", f"{base}/incidents/{key}/clip"
            case "heartbeat":
                return "POST", f"{base}/heartbeats"
            case "motion":
                return "POST", f"{base}/motion"

    def send(self, item: OutboxItem) -> None:
        method, url = self._route(item)
        timeout = httpx.Timeout(30.0 if item.kind == "clip" else 10.0, connect=5.0)
        try:
            resp = self._http.request(
                method,
                url,
                content=item.body,
                headers={"X-Site-Key": self._api_key, "Content-Type": item.content_type},
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise CentralUnavailable(f"{type(exc).__name__} sending {item.kind}") from exc
        status = resp.status_code
        if status == 409 or 200 <= status < 300:
            return
        if status in (401, 403):
            log.error(
                "central rejected site key for %s (HTTP %d) - check SITE_API_KEYS",
                self.site_id,
                status,
            )
            raise CentralUnavailable(f"central refused credentials ({status})")
        if status >= 500 or status in (408, 429):
            raise CentralUnavailable(f"central returned {status}")
        raise CentralRejected(f"central rejected {item.kind} {item.key} with {status}", status)


class Forwarder:
    def __init__(self, outbox: Outbox, clients: Mapping[str, CentralClient], clock: Clock) -> None:
        self._outbox = outbox
        self._clients = clients
        self._clock = clock
        self._warned_sites: set[str] = set()

    def run_once(self) -> int:
        try:
            items = self._outbox.due(self._clock.now())
        except sqlite3.Error:
            log.exception("outbox read failed")
            return 0
        sent = 0
        for item in items:
            client = self._clients.get(item.site_id)
            if client is None:
                if item.site_id not in self._warned_sites:
                    self._warned_sites.add(item.site_id)
                    log.error("no central client for site %s; leaving items pending", item.site_id)
                continue
            try:
                try:
                    client.send(item)
                except CentralRejected as exc:
                    log.error("dead-lettering item: %s", redact_url(str(exc)))
                    self._outbox.dead_letter(
                        item.id, item.version, self._clock.now(), exc.status_code, str(exc)
                    )
                    continue
                self._outbox.mark_sent(item.id, item.version)
                sent += 1
            except CentralUnavailable as exc:
                log.warning("central unavailable: %s", redact_url(str(exc)))
                self._mark_failed(item)
                return sent
            except sqlite3.Error:
                log.exception("outbox update failed")
                return sent
            except Exception as exc:
                log.error("unexpected error sending %s: %s", item.kind, redact_url(str(exc)))
                log.exception("send failure details")
                self._mark_failed(item)
                return sent
        return sent

    def _mark_failed(self, item: OutboxItem) -> None:
        try:
            self._outbox.mark_failed(item.id, item.version, self._clock.now())
        except sqlite3.Error:
            log.exception("outbox mark_failed failed")
