"""Console settings and the site registry."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml


@dataclass(frozen=True)
class ConsoleSettings:
    data_dir: Path
    sites_file: Path
    session_secret: str = ""
    operator_user: str = ""
    operator_password_hash: str = ""

    @classmethod
    def from_env(cls) -> "ConsoleSettings":
        env = os.environ
        return cls(
            data_dir=Path(env.get("SITEWATCH_DATA_DIR", "data")),
            sites_file=Path(env.get("SITEWATCH_SITES_FILE", "config/console/sites.yaml")),
            session_secret=env.get("SITEWATCH_SESSION_SECRET", ""),
            operator_user=env.get("SITEWATCH_OPERATOR_USER", ""),
            operator_password_hash=env.get("SITEWATCH_OPERATOR_PASSWORD_HASH", ""),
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
