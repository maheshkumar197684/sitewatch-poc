"""Console settings and the site registry."""

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import yaml

_TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
TOPIC_MIN_LENGTH = 24
TOPIC_PLACEHOLDER = "sitewatch-change-me"  # the .env.example value
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale CGNAT range
_TRUE = {"1", "true", "yes", "on"}
# Shown on the sign-in page until SITEWATCH_SUPPORT_CONTACT is set. A visible fill-in, never a
# made-up address, so nobody mistakes it for a real support line.
SUPPORT_CONTACT_PLACEHOLDER = "[Support email]"

# Incident archive: how long a handled incident stays live before it moves to the archive.
# Live windows are 12 or 24 hours only; the package sets the default, live_window_hours overrides.
PACKAGE_WINDOWS: dict[str, int] = {"alert": 12, "pro": 24, "guarded": 24}
DEFAULT_WINDOW_HOURS = 24
_ALLOWED_WINDOWS = (12, 24)
# Archived incidents are removed this many days after first_received_at.
RETENTION_DAYS = 730


def _flag(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in _TRUE


def _opt_path(value: str | None) -> Path | None:
    return Path(value.strip()) if value and value.strip() else None


def bind_class(host: str) -> str:
    """'loopback', 'tailscale', 'wildcard', 'lan' (any other IP) or 'name' (not an IP)."""
    host = host.strip().strip("[]")
    if host in ("", "0.0.0.0", "::"):
        return "wildcard"
    if host == "localhost":
        return "loopback"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "name"
    if ip.is_loopback:
        return "loopback"
    if ip.version == 4 and ip in _TAILSCALE_NET:
        return "tailscale"
    if ip.is_unspecified:
        return "wildcard"
    return "lan"


COMPOSE_NTFY_HOST = "ntfy"  # the compose service name: traffic stays on the compose network


DEFAULT_BASE_URL = "http://127.0.0.1:2586"  # ntfy as published on the laptop (compose)


def url_class(url: str, allow_internal: bool = False) -> str:
    """Transport class of an ntfy URL: 'tls' (https); for the compose service name 'ntfy',
    'internal' when allow_internal (only NTFY_URL as the console uses it, inside compose) and
    otherwise 'compose' (on the host 'ntfy' resolves through the host's DNS / hosts file, maybe
    to a LAN machine); else bind_class() of the host ('loopback', 'tailscale', 'wildcard',
    'lan', 'name')."""
    parts = urlsplit(url)
    if parts.scheme.lower() == "https":
        return "tls"
    host = (parts.hostname or "").lower()
    if host == COMPOSE_NTFY_HOST:
        return "internal" if allow_internal else "compose"
    return bind_class(host)


_SAFE = {"loopback", "tailscale", "tls", "internal"}


@dataclass(frozen=True)
class NotifySettings:
    """Phone push via a self-hosted ntfy server. Off when NTFY_URL is unset.

    The secrets are left out of repr() so the settings can never leak into a log line.
    """

    url: str = ""
    topic: str = ""
    token: str = field(default="", repr=False)
    user: str = ""
    password: str = field(default="", repr=False)
    public_url: str = ""  # optional console URL for the notification's click link
    # Where ntfy is published for the phone (compose `${NTFY_BIND}:2586`, R40): loopback or a
    # Tailscale 100.64.0.0/10 address; any other (Wi-Fi) address only with the cleartext flag.
    bind: str = "127.0.0.1"
    # The phone-facing URL (NTFY_BASE_URL); `sitewatch push-test` publishes there.
    base_url: str = ""
    allow_cleartext_lan: bool = False
    # Snapshots become capability URLs on ntfy (/file/<id> needs no login, R40): switchable.
    attach_snapshot: bool = True

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "NotifySettings":
        env = os.environ if env is None else env
        return cls(
            url=env.get("NTFY_URL", "").strip().rstrip("/"),
            topic=env.get("NTFY_TOPIC", "").strip(),
            token=env.get("NTFY_PUBLISHER_TOKEN", "").strip(),
            user=env.get("NTFY_PUBLISHER_USER", "").strip(),
            password=env.get("NTFY_PUBLISHER_PASSWORD", ""),
            public_url=env.get("CONSOLE_PUBLIC_URL", "").strip().rstrip("/"),
            bind=env.get("NTFY_BIND", "").strip() or "127.0.0.1",
            base_url=env.get("NTFY_BASE_URL", "").strip().rstrip("/"),
            allow_cleartext_lan=_flag(env.get("NTFY_ALLOW_CLEARTEXT_LAN"), False),
            attach_snapshot=_flag(env.get("NTFY_ATTACH_SNAPSHOT"), True),
        )

    @property
    def public_base_url(self) -> str:
        """The phone-facing URL, also what `sitewatch push-test` publishes to from the host.
        Never the compose-internal NTFY_URL."""
        return self.base_url or DEFAULT_BASE_URL

    def _transports(self) -> list[tuple[str, str]]:
        """(variable name, class) of every path a push or a login travels."""
        return [
            ("NTFY_URL", url_class(self.url, allow_internal=True)),  # console, inside compose
            ("NTFY_BIND", bind_class(self.bind)),
            ("NTFY_BASE_URL", url_class(self.public_base_url)),  # phone, and push-test (host)
        ]

    def validate(self) -> None:
        """Raises ValueError (naming variables, never values) when push is on but unsafe or
        incomplete."""
        if not self.enabled:
            return
        if not _TOPIC_RE.fullmatch(self.topic):
            raise ValueError("NTFY_TOPIC must be set (letters, digits, - and _) when NTFY_URL is")
        if self.topic == TOPIC_PLACEHOLDER or len(self.topic) < TOPIC_MIN_LENGTH:
            raise ValueError(
                f"NTFY_TOPIC must be random and at least {TOPIC_MIN_LENGTH} characters "
                "(not the .env.example placeholder)"
            )
        if not self.token and not (self.user and self.password):
            raise ValueError(
                "set NTFY_PUBLISHER_TOKEN, or NTFY_PUBLISHER_USER and NTFY_PUBLISHER_PASSWORD"
            )
        if self.public_url:
            parts = urlsplit(self.public_url)
            if (
                not self.public_url.isascii()
                or parts.scheme not in ("http", "https")
                or not parts.hostname
                or any(ch.isspace() for ch in self.public_url)
            ):
                raise ValueError("CONSOLE_PUBLIC_URL must be an ASCII http(s):// URL")
        if bind_class(self.bind) == "name":
            raise ValueError("NTFY_BIND must be an IP address")
        for name, kind in self._transports():
            if kind == "wildcard":
                raise ValueError(f"{name} must not be a wildcard address (0.0.0.0 / ::)")
            if kind == "compose":
                raise ValueError(
                    f"{name} must not use the compose service name '{COMPOSE_NTFY_HOST}': it "
                    "only resolves inside compose (on the laptop it could resolve anywhere). "
                    f"Use {DEFAULT_BASE_URL} or http://<laptop-tailscale-ip>:2586"
                )
            if kind not in _SAFE and not self.allow_cleartext_lan:
                what = "uses a host name over plain HTTP" if kind == "name" else "is a LAN address"
                raise ValueError(
                    f"{name} {what}: ntfy traffic (logins, alert text, snapshots) "
                    "would cross that network as cleartext HTTP. Use loopback, the laptop's "
                    "Tailscale 100.x address, the compose service, or https; or set "
                    "NTFY_ALLOW_CLEARTEXT_LAN=true for a plain Wi-Fi demo (docs/demo-push.md)"
                )

    def transport_warning(self) -> str | None:
        """The warning to log at every start when cleartext LAN mode is in use."""
        if not self.enabled or not self.allow_cleartext_lan:
            return None
        lan = [name for name, kind in self._transports() if kind not in _SAFE]
        if not lan:
            return None
        return (
            f"CLEARTEXT LAN MODE ({', '.join(lan)}; NTFY_ALLOW_CLEARTEXT_LAN=true): phone "
            "logins, alert text and snapshots cross that network unencrypted; anyone on it can "
            "read them. Use Tailscale instead."
        )


@dataclass(frozen=True)
class ConsoleSettings:
    data_dir: Path
    sites_file: Path
    session_secret: str = ""
    operator_user: str = ""
    operator_password_hash: str = ""
    notify: NotifySettings = field(default_factory=NotifySettings)
    # argon2 hash of the optional enricher's X-Service-Key (Task 14). Empty = no service key.
    enricher_key_hash: str = ""
    # The enricher only sees incidents received within this many hours (R44).
    enrich_max_age_h: float = 6.0
    # Read-only seed for the setup mockup (/next-phase): the site agent's config directories.
    setup_sites_dir: Path | None = None
    setup_templates_dir: Path | None = None
    # Frigate go2rtc API the live video page relays from (empty = live video off).
    video_relay_url: str = ""
    # The support line on the sign-in page (one value: an email address or phone number).
    support_contact: str = SUPPORT_CONTACT_PLACEHOLDER

    @classmethod
    def from_env(cls) -> "ConsoleSettings":
        env = os.environ
        return cls(
            data_dir=Path(env.get("SITEWATCH_DATA_DIR", "data")),
            sites_file=Path(env.get("SITEWATCH_SITES_FILE", "config/console/sites.yaml")),
            session_secret=env.get("SITEWATCH_SESSION_SECRET", ""),
            operator_user=env.get("SITEWATCH_OPERATOR_USER", ""),
            operator_password_hash=env.get("SITEWATCH_OPERATOR_PASSWORD_HASH", ""),
            notify=NotifySettings.from_env(env),
            enricher_key_hash=env.get("SITEWATCH_ENRICHER_KEY_HASH", "").strip(),
            enrich_max_age_h=float(env.get("ENRICH_MAX_AGE_H", "").strip() or 6),
            setup_sites_dir=_opt_path(env.get("SITEWATCH_SETUP_SITES_DIR")),
            setup_templates_dir=_opt_path(env.get("SITEWATCH_SETUP_TEMPLATES_DIR")),
            video_relay_url=env.get("SITEWATCH_VIDEO_RELAY_URL", "").strip().rstrip("/"),
            support_contact=env.get("SITEWATCH_SUPPORT_CONTACT", "").strip()
            or SUPPORT_CONTACT_PLACEHOLDER,
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "console.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def archive_dir(self) -> Path:
        return self.data_dir / "archive"


@dataclass(frozen=True)
class SiteRecord:
    site_id: str
    name: str
    site_type: str
    timezone: str
    key_hash: str
    package: str | None = None
    # The effective live window (hours): live_window_hours if valid, else the package default.
    live_window_hours: int = DEFAULT_WINDOW_HOURS
    window_error: str | None = None


def site_window(package: Any, hours: Any) -> tuple[str | None, int, str | None]:
    """(package, effective live window in hours, error) from a sites.yaml entry's raw values.

    An unknown package or a window other than 12 or 24 is reported, never fatal: the site
    keeps its package default (or 24)."""
    errors: list[str] = []
    pkg = str(package).strip().lower() if package is not None and str(package).strip() else None
    window = DEFAULT_WINDOW_HOURS
    if pkg is not None:
        if pkg in PACKAGE_WINDOWS:
            window = PACKAGE_WINDOWS[pkg]
        else:
            errors.append(f"unknown package '{package}'")
    if hours is not None:
        if isinstance(hours, int) and not isinstance(hours, bool) and hours in _ALLOWED_WINDOWS:
            window = hours
        else:
            errors.append("live_window_hours must be 12 or 24")
    return pkg, window, "; ".join(errors) or None


def read_sites_doc(path: Path) -> dict[str, Any]:
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    return cast("dict[str, Any]", raw) if isinstance(raw, dict) else {}


def load_sites(path: Path) -> list[SiteRecord]:
    items: Any = read_sites_doc(path).get("sites") or []
    out: list[SiteRecord] = []
    for d in cast("list[dict[str, Any]]", items):
        package, window, error = site_window(d.get("package"), d.get("live_window_hours"))
        out.append(
            SiteRecord(
                site_id=str(d["site_id"]),
                name=str(d.get("name", d["site_id"])),
                site_type=str(d.get("site_type", "")),
                timezone=str(d.get("timezone", "UTC")),
                key_hash=str(d.get("key_hash") or ""),
                package=package,
                live_window_hours=window,
                window_error=error,
            )
        )
    return out
