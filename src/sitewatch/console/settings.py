"""Console settings and the site registry."""

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml

_TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
TOPIC_MIN_LENGTH = 24
TOPIC_PLACEHOLDER = "sitewatch-change-me"  # the .env.example value
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale CGNAT range
_TRUE = {"1", "true", "yes", "on"}


def _flag(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in _TRUE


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
            allow_cleartext_lan=_flag(env.get("NTFY_ALLOW_CLEARTEXT_LAN"), False),
            attach_snapshot=_flag(env.get("NTFY_ATTACH_SNAPSHOT"), True),
        )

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
        kind = bind_class(self.bind)
        if kind == "wildcard":
            raise ValueError("NTFY_BIND must not be a wildcard address (0.0.0.0 / ::)")
        if kind == "name":
            raise ValueError("NTFY_BIND must be an IP address")
        if kind == "lan" and not self.allow_cleartext_lan:
            raise ValueError(
                "NTFY_BIND is a LAN address: ntfy would serve logins and snapshots over "
                "cleartext HTTP on that network. Use the laptop's Tailscale 100.x address, or set "
                "NTFY_ALLOW_CLEARTEXT_LAN=true for a plain Wi-Fi demo (docs/demo-push.md)"
            )

    def transport_warning(self) -> str | None:
        """The warning to log at every start when cleartext LAN mode is in use."""
        if self.enabled and bind_class(self.bind) == "lan" and self.allow_cleartext_lan:
            return (
                "CLEARTEXT LAN MODE: ntfy is published on a Wi-Fi/LAN address "
                "(NTFY_ALLOW_CLEARTEXT_LAN=true). Phone logins, alert text and snapshots cross "
                "that network unencrypted; anyone on it can read them. Use Tailscale instead."
            )
        return None


@dataclass(frozen=True)
class ConsoleSettings:
    data_dir: Path
    sites_file: Path
    session_secret: str = ""
    operator_user: str = ""
    operator_password_hash: str = ""
    notify: NotifySettings = field(default_factory=NotifySettings)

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
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "console.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"


@dataclass(frozen=True)
class SiteRecord:
    site_id: str
    name: str
    site_type: str
    timezone: str
    key_hash: str


def read_sites_doc(path: Path) -> dict[str, Any]:
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    return cast("dict[str, Any]", raw) if isinstance(raw, dict) else {}


def load_sites(path: Path) -> list[SiteRecord]:
    items: Any = read_sites_doc(path).get("sites") or []
    out: list[SiteRecord] = []
    for d in cast("list[dict[str, Any]]", items):
        out.append(
            SiteRecord(
                site_id=str(d["site_id"]),
                name=str(d.get("name", d["site_id"])),
                site_type=str(d.get("site_type", "")),
                timezone=str(d.get("timezone", "UTC")),
                key_hash=str(d.get("key_hash") or ""),
            )
        )
    return out
