"""Read-only seed for the setup mockup: the real site, camera and rule configuration.

Built from the site agent's own loader (no second parser). Nothing here writes, and the seed
carries no secret: no site key hash, no RTSP URL, no credential.
"""

import logging
from collections.abc import Mapping
from pathlib import Path

import yaml
from pydantic import ValidationError

from sitewatch.console.settings import DEFAULT_WINDOW_HOURS, SiteRecord
from sitewatch.site_agent.config import ConfigError, Rule, Schedule, SiteConfig, load_sites

log = logging.getLogger(__name__)

UNAVAILABLE = "Site configuration not available"


def _schedule(schedule: Schedule | None) -> list[dict[str, object]] | None:
    # Wall-clock "HH:MM" stays in the API (it feeds <input type="time">); the page shows it
    # US style through Wardline.time.clock, "6:00 PM".
    if schedule is None:
        return None
    return [
        {
            "days": sorted(w.days),
            "start": w.start.strftime("%H:%M"),
            "end": w.end.strftime("%H:%M"),
        }
        for w in schedule.windows
    ]


def _rule(rule: Rule) -> dict[str, object]:
    return {
        "id": rule.id,
        "description": rule.description,
        "kind": rule.kind,
        "objects": list(rule.objects),
        "zones": rule.zones,
        "cameras": rule.cameras,
        "min_duration_s": rule.min_duration_s,
        "min_score": rule.min_score,
        "verdict_on_match": rule.verdict_on_match,
        "priority": rule.priority,
        "schedule": _schedule(rule.schedule),
    }


def _site(
    site: SiteConfig,
    snapshots: Mapping[tuple[str, str], str],
    record: SiteRecord | None,
) -> dict[str, object]:
    return {
        "site_id": site.site_id,
        "name": site.name,
        "site_type": site.site_type,
        "timezone": site.timezone,
        "package": record.package if record else None,
        "live_window_hours": record.live_window_hours if record else DEFAULT_WINDOW_HOURS,
        "schedule": _schedule(site.monitoring_schedule),
        "cameras": [
            {
                "name": c.name,
                "zones": list(c.zones),
                "snapshot_incident_id": snapshots.get((site.site_id, c.name)),
            }
            for c in site.cameras
        ],
        "rules": [_rule(r) for r in site.rules],
    }


def build_setup_seed(
    sites_dir: Path | None,
    templates_dir: Path | None,
    snapshots: Mapping[tuple[str, str], str],
    records: Mapping[str, SiteRecord] | None = None,
) -> dict[str, object]:
    """The sites with their cameras and rules, or an empty list and a fixed error message."""
    if sites_dir is None or templates_dir is None or not sites_dir.is_dir():
        return {"sites": [], "error": UNAVAILABLE}
    try:
        loaded = load_sites(sites_dir, templates_dir)
    except (ConfigError, OSError, yaml.YAMLError, ValidationError) as exc:
        # Type only: the message can quote file contents.
        log.warning("setup mockup: site configuration not loaded (%s)", type(exc).__name__)
        return {"sites": [], "error": UNAVAILABLE}
    return {
        "sites": [
            _site(loaded[sid], snapshots, (records or {}).get(sid)) for sid in sorted(loaded)
        ],
        "error": None,
    }
