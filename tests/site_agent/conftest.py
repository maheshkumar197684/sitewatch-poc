from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pytest
import yaml

from sitewatch.site_agent.config import Rule, SiteConfig, load_sites
from sitewatch.site_agent.frigate_adapter import FrigateObjectUpdate
from sitewatch.site_agent.rules import ObjectState
from tests.conftest import FakeClock

TEMPLATES = Path("config/rules/templates")


def write_demo_config(
    tmp_path: Path,
    overrides: dict[str, dict[str, Any]] | None = None,
    extra_zone_in_rule: str | None = None,
    timezone: str | None = None,
) -> Path:
    """Write a construction-b site file into tmp_path/sites and return that directory."""
    sites_dir = tmp_path / "sites"
    sites_dir.mkdir()
    site: dict[str, Any] = {
        "site_id": "construction-b",
        "name": "Construction B",
        "template": "construction",
        "timezone": timezone or "America/Denver",
        "monitoring_schedule": {"windows": [{"start": "18:00", "end": "06:00"}]},
        "cameras": [{"name": "con_yard", "zones": ["perimeter", "equipment_yard"]}],
    }
    if overrides:
        site["overrides"] = overrides
    if extra_zone_in_rule:
        site["extra_rules"] = [
            {
                "id": "X-01",
                "description": "extra",
                "objects": ["person"],
                "zones": [extra_zone_in_rule],
            }
        ]
    (sites_dir / "construction-b.yaml").write_text(yaml.safe_dump(site), encoding="utf-8")
    return sites_dir


_DENVER = ZoneInfo("America/Denver")
NIGHT = datetime(2026, 12, 21, 23, 0, tzinfo=_DENVER)
DAY_NOON = datetime(2026, 12, 21, 12, 0, tzinfo=_DENVER)
SITE: SiteConfig = load_sites(Path("config/sites"), TEMPLATES)["construction-b"]


def obj(
    label: str,
    score: float = 0.9,
    zones: Iterable[str] = (),
    in_zone_s: int = 0,
    false_positive: bool = False,
    camera: str = "con_yard",
    now: datetime = NIGHT,
) -> ObjectState:
    entered = now - timedelta(seconds=in_zone_s)
    zone_set = frozenset(zones)
    return ObjectState(
        event_id="evt-1",
        camera=camera,
        label=label,
        top_score=score,
        false_positive=false_positive,
        current_zones=zone_set,
        zone_entered_at=dict.fromkeys(zone_set, entered),
        first_seen=entered,
        last_seen=now,
        ended=False,
    )


def person(
    zones: Iterable[str],
    score: float,
    in_zone_s: int,
    false_positive: bool = False,
    now: datetime = NIGHT,
) -> ObjectState:
    return obj("person", score, zones, in_zone_s, false_positive, now=now)


def with_rules(site: SiteConfig, *rules: Rule) -> SiteConfig:
    return site.model_copy(update={"rules": [*site.rules, *rules]})


def allow_rule(
    rule_id: str, zones: list[str] | None = None, cameras: list[str] | None = None
) -> Rule:
    return Rule(
        id=rule_id,
        description="allowed",
        kind="allow",
        objects=["person"],
        zones=zones,
        cameras=cameras,
    )


def review_rule(rule_id: str, zones: list[str] | None = None) -> Rule:
    return Rule(
        id=rule_id,
        description="review me",
        objects=["person"],
        zones=zones,
        verdict_on_match="REVIEW",
        priority="medium",
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NIGHT)


def upd(
    event_id: str,
    camera: str = "con_yard",
    label: str = "person",
    zones: list[str] | None = None,
    score: float = 0.9,
    false_positive: bool = False,
    type_: Literal["new", "update"] = "update",
    at: datetime = NIGHT,
) -> FrigateObjectUpdate:
    """A Frigate new/update message. The tracker ignores Frigate times (it uses its clock)."""
    return FrigateObjectUpdate(
        type=type_,
        event_id=event_id,
        camera=camera,
        label=label,
        score=score,
        top_score=score,
        current_zones=list(zones or []),
        false_positive=false_positive,
        start_time=at,
        end_time=None,
        has_snapshot=True,
        has_clip=False,
    )


def end(
    event_id: str,
    camera: str = "con_yard",
    label: str = "person",
    zones: list[str] | None = None,
    score: float = 0.9,
    at: datetime = NIGHT,
) -> FrigateObjectUpdate:
    """A Frigate end message (Frigate often sends it with empty current_zones)."""
    return upd(event_id, camera, label, zones, score, at=at).model_copy(
        update={"type": "end", "end_time": at}
    )
