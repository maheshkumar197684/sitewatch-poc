"""Per-site configuration: monitoring schedules, rules, and rule templates."""

import hashlib
from datetime import datetime, time, tzinfo
from pathlib import Path
from typing import Any, Literal, Self, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from sitewatch.contracts import Priority

Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAYS: tuple[Day, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SiteType = Literal["warehouse", "construction", "retail", "care"]


class ConfigError(Exception):
    """A site or template file is invalid. Names the file so a guard can see what broke."""

    def __init__(self, path: Path, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimeWindow(_Model):
    """Local wall-clock window. start > end means overnight, owned by the start day."""

    days: set[Day] = Field(default_factory=lambda: set(_DAYS))
    start: time
    end: time

    @field_validator("start", "end", mode="before")
    @classmethod
    def _time_must_be_quoted(cls, value: object) -> object:
        if isinstance(value, int):
            raise ValueError('times must be quoted strings, e.g. start: "18:00"')
        return value

    @model_validator(mode="after")
    def _start_differs_from_end(self) -> Self:
        if self.start == self.end:
            raise ValueError("window start and end must differ")
        return self

    def contains(self, local: datetime) -> bool:
        t = local.time().replace(tzinfo=None)
        today = _DAYS[local.weekday()]
        if self.start < self.end:
            return today in self.days and self.start <= t < self.end
        if t >= self.start:
            return today in self.days
        if t < self.end:
            return _DAYS[(local.weekday() - 1) % 7] in self.days
        return False


class Schedule(_Model):
    windows: list[TimeWindow]

    def is_active(self, local_dt: datetime, tz: tzinfo | None = None) -> bool:
        """Whether `local_dt` falls in a window; converted to `tz` first when given."""
        if local_dt.tzinfo is None:
            raise ValueError("Schedule.is_active requires an aware datetime")
        if tz is not None:
            local_dt = local_dt.astimezone(tz)
        return any(w.contains(local_dt) for w in self.windows)


class Rule(_Model):
    id: str
    description: str
    kind: Literal["alert", "allow"] = "alert"
    cameras: list[str] | None = Field(default=None, min_length=1)
    zones: list[str] | None = Field(default=None, min_length=1)
    objects: list[str]
    schedule: Schedule | None = None
    min_score: float = 0.7
    min_duration_s: int = 0
    verdict_on_match: Literal["ALERT", "REVIEW"] = "ALERT"
    priority: Priority = "high"


class CameraConfig(_Model):
    name: str
    zones: list[str]


class SiteConfig(_Model):
    site_id: str
    name: str
    site_type: SiteType
    timezone: str
    monitoring_schedule: Schedule
    cameras: list[CameraConfig]
    rules: list[Rule]
    config_version: str

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError(f"unknown timezone '{value}'") from exc
        return value

    @model_validator(mode="after")
    def _rules_fit_site(self) -> Self:
        zones_by_camera = {c.name: set(c.zones) for c in self.cameras}
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"duplicate rule id '{rule.id}'")
            seen.add(rule.id)
            cameras = rule.cameras if rule.cameras is not None else list(zones_by_camera)
            for camera in cameras:
                if camera not in zones_by_camera:
                    raise ValueError(f"rule {rule.id}: unknown camera '{camera}'")
            available = {z for c in cameras for z in zones_by_camera[c]}
            for zone in rule.zones or []:
                if zone not in available:
                    raise ValueError(f"rule {rule.id}: unknown zone '{zone}'")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _read_yaml(path: Path) -> tuple[dict[str, Any], bytes]:
    try:
        raw = path.read_bytes()
        data = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(path, f"cannot read YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(path, "top level must be a mapping")
    return data, raw  # pyright: ignore[reportUnknownVariableType]


def _describe(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in exc.errors()
    )


def _is_list_of(value: object, item_type: type) -> bool:
    return isinstance(value, list) and all(isinstance(i, item_type) for i in cast(list[Any], value))


def _is_mapping_of_mappings(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    return all(
        isinstance(k, str) and isinstance(v, dict) for k, v in cast(dict[Any, Any], value).items()
    )


def _load_site(path: Path, templates_dir: Path) -> SiteConfig:
    data, site_bytes = _read_yaml(path)
    template_name = data.pop("template", None)
    overrides: object = data.pop("overrides", None) or {}
    extra_rules: object = data.pop("extra_rules", None) or []
    disabled: object = data.pop("disabled_rules", None) or []
    if not isinstance(template_name, str):
        raise ConfigError(path, "missing 'template'")
    if not _is_mapping_of_mappings(overrides):
        raise ConfigError(path, "'overrides' must be a mapping of rule id to a mapping of fields")
    if not _is_list_of(disabled, str):
        raise ConfigError(path, "'disabled_rules' must be a list of rule ids")
    if not _is_list_of(extra_rules, dict):
        raise ConfigError(path, "'extra_rules' must be a list of rule mappings")

    template_path = templates_dir / f"{template_name}.yaml"
    if not template_path.is_file():
        raise ConfigError(path, f"unknown template '{template_name}'")
    template, template_bytes = _read_yaml(template_path)
    template_rules: object = template.get("rules") or []
    if not _is_list_of(template_rules, dict) or not all(
        isinstance(r.get("id"), str) for r in cast(list[dict[str, Any]], template_rules)
    ):
        raise ConfigError(
            template_path, "'rules' must be a list of mappings, each with a string 'id'"
        )
    rule_overrides = cast(dict[str, dict[str, Any]], overrides)
    disabled_ids = cast(list[str], disabled)
    extra = cast(list[dict[str, Any]], extra_rules)
    base_rules = cast(list[dict[str, Any]], template_rules)
    template_ids = {r["id"] for r in base_rules}

    for rule_id in [*rule_overrides, *disabled_ids]:
        if rule_id not in template_ids:
            raise ConfigError(path, f"unknown rule id '{rule_id}' in overrides/disabled_rules")

    raw_rules = [
        {**r, **rule_overrides.get(r["id"], {})} for r in base_rules if r["id"] not in disabled_ids
    ]
    version = hashlib.sha256(site_bytes + template_bytes).hexdigest()[:12]
    try:
        return SiteConfig.model_validate(
            {
                **data,
                "site_type": template.get("site_type"),
                "rules": [*raw_rules, *extra],
                "config_version": version,
            }
        )
    except ValidationError as exc:
        raise ConfigError(path, _describe(exc)) from exc


def load_sites(sites_dir: Path, templates_dir: Path) -> dict[str, SiteConfig]:
    """Load every `*.yaml` in `sites_dir`, resolving templates, overrides and extra rules."""
    sites: dict[str, SiteConfig] = {}
    for path in sorted(sites_dir.glob("*.yaml")):
        try:
            site = _load_site(path, templates_dir)
        except ConfigError:
            raise
        except Exception as exc:  # defence in depth: a reload must never crash on bad config
            raise ConfigError(path, f"unexpected {type(exc).__name__}: {exc}") from exc
        if site.site_id in sites:
            raise ConfigError(path, f"duplicate site_id '{site.site_id}'")
        sites[site.site_id] = site
    return sites
