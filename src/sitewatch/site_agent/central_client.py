"""Forwards outbox items to the central console's ingest API."""

import logging
import sqlite3
from collections.abc import Mapping
from urllib.parse import quote

import httpx

from sitewatch.clock import Clock
from sitewatch.contracts import is_valid_incident_id
from sitewatch.logging_utils import redact_url
from sitewatch.site_agent.outbox import Outbox, OutboxItem

log = logging.getLogger(__name__)


class CentralUnavailable(Exception):
    """Central unreachable or erroring; retry later."""


class CentralAuthRejected(CentralUnavailable):
    """Central refused this site's credentials (401/403): a per-site failure (R46).

    Retryable (the key may be fixed or rotated back) but says nothing about other
    sites, so the forwarder backs off this site only and keeps delivering the rest.
    """


class CentralRejected(Exception):
    """Central permanently refused the item (4xx other than 409)."""

    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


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
            if not is_valid_incident_id(item.key):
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
            raise CentralAuthRejected(f"central refused credentials ({status})")
        if status >= 500 or status in (408, 429):
            raise CentralUnavailable(f"central returned {status}")
        raise CentralRejected(f"central rejected {item.kind} {item.key} with {status}", status)


_NO_CLIENT_WARN_EVERY_S = 300.0


class Forwarder:
    """Sends due outbox items, isolating sites from each other (R46).

    - Items of sites without a client (no key in SITE_API_KEYS, or a site removed from
      config) are never fetched, so they cannot fill the batch; they stay pending and
      are delivered once a key appears. A WARNING names such sites (rate-limited).
    - 401/403 for one site backs off that item and skips the rest of that site's items
      this pass; other sites continue.
    - Transport errors, 5xx, 408 and 429 mean central itself is unavailable: the item
      backs off and the whole pass stops.
    """

    def __init__(self, outbox: Outbox, clients: Mapping[str, CentralClient], clock: Clock) -> None:
        self._outbox = outbox
        self._clients = clients
        self._clock = clock
        self._no_client_warned_at: dict[str, float] = {}

    def run_once(self) -> int:
        now = self._clock.now()
        try:
            self._warn_sites_without_client(now.timestamp())
            items = self._outbox.due(now, site_ids=self._clients.keys())
        except sqlite3.Error:
            log.exception("outbox read failed")
            return 0
        sent = 0
        skipped_sites: set[str] = set()
        for item in items:
            if item.site_id in skipped_sites:
                continue
            client = self._clients.get(item.site_id)
            if client is None:  # due() already filters these; defensive only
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
            except CentralAuthRejected as exc:
                log.warning(
                    "site %s: %s; backing off this site only",
                    item.site_id,
                    redact_url(str(exc)),
                )
                self._mark_failed(item)
                skipped_sites.add(item.site_id)
            except CentralUnavailable as exc:
                log.warning("central unavailable: %s", redact_url(str(exc)))
                self._mark_failed(item)
                return sent
            except sqlite3.Error:
                log.exception("outbox update failed")
                return sent
            except Exception as exc:
                log.error(
                    "unexpected error sending %s for site %s: %s",
                    item.kind,
                    item.site_id,
                    redact_url(str(exc)),
                )
                log.exception("send failure details")
                self._mark_failed(item)
                skipped_sites.add(item.site_id)
        return sent

    def _warn_sites_without_client(self, now_ts: float) -> None:
        orphaned = self._outbox.pending_sites() - set(self._clients)
        for site_id in sorted(orphaned):
            last = self._no_client_warned_at.get(site_id)
            if last is not None and now_ts - last < _NO_CLIENT_WARN_EVERY_S:
                continue
            self._no_client_warned_at[site_id] = now_ts
            log.warning(
                "site %s has pending outbox items but no central client (no key in "
                "SITE_API_KEYS, or site removed from config); they stay queued until a key "
                "is configured",
                site_id[:64],
            )

    def _mark_failed(self, item: OutboxItem) -> None:
        try:
            self._outbox.mark_failed(item.id, item.version, self._clock.now())
        except sqlite3.Error:
            log.exception("outbox mark_failed failed")
