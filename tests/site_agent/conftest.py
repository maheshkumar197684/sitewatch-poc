from pathlib import Path
from typing import Any

import yaml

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
