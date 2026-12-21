"""Forwards outbox items to the central console's ingest API."""

import logging
from collections.abc import Mapping

import httpx

from sitewatch.clock import Clock
from sitewatch.logging_utils import redact_url
from sitewatch.site_agent.outbox import Outbox, OutboxItem

log = logging.getLogger(__name__)


class CentralUnavailable(Exception):
    """Central unreachable or erroring; retry later."""


class CentralRejected(Exception):
    """Central permanently refused the item (4xx other than 409)."""


class CentralClient:
    def __init__(self, base_url: str, site_id: str, api_key: str, http: httpx.Client) -> None:
        self._base = base_url.rstrip("/")
        self.site_id = site_id
        self._api_key = api_key
        self._http = http

    def _route(self, item: OutboxItem) -> tuple[str, str]:
        base = f"{self._base}/api/v1/ingest"
        match item.kind:
            case "incident":
                return "PUT", f"{base}/incidents/{item.key}"
            case "snapshot":
                return "PUT", f"{base}/incidents/{item.key}/snapshot"
            case "clip":
                return "PUT", f"{base}/incidents/{item.key}/clip"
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
        if status >= 500:
            raise CentralUnavailable(f"central returned {status}")
        raise CentralRejected(f"central rejected {item.kind} {item.key} with {status}")


class Forwarder:
    def __init__(self, outbox: Outbox, clients: Mapping[str, CentralClient], clock: Clock) -> None:
        self._outbox = outbox
        self._clients = clients
        self._clock = clock
        self._warned_sites: set[str] = set()

    def run_once(self) -> int:
        sent = 0
        for item in self._outbox.due(self._clock.now()):
            client = self._clients.get(item.site_id)
            if client is None:
                if item.site_id not in self._warned_sites:
                    self._warned_sites.add(item.site_id)
                    log.error("no central client for site %s; leaving items pending", item.site_id)
                continue
            try:
                client.send(item)
            except CentralUnavailable as exc:
                log.warning("central unavailable: %s", redact_url(str(exc)))
                self._outbox.mark_failed(item.id, self._clock.now())
                return sent
            except CentralRejected as exc:
                log.error("dropping item: %s", redact_url(str(exc)))
                self._outbox.mark_sent(item.id)
                continue
            self._outbox.mark_sent(item.id)
            sent += 1
        return sent
