"""Console settings and the site registry."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml

_TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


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
        )

    def validate(self) -> None:
        """Raises ValueError (naming variables, never values) when push is on but incomplete."""
        if not self.enabled:
            return
        if not _TOPIC_RE.fullmatch(self.topic):
            raise ValueError("NTFY_TOPIC must be set (letters, digits, - and _) when NTFY_URL is")
        if not self.token and not (self.user and self.password):
            raise ValueError(
                "set NTFY_PUBLISHER_TOKEN, or NTFY_PUBLISHER_USER and NTFY_PUBLISHER_PASSWORD"
            )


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
