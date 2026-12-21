from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from sitewatch.site_agent.config import ConfigError, Schedule, TimeWindow, load_sites
from tests.site_agent.conftest import TEMPLATES, write_demo_config

CHI = ZoneInfo("America/Chicago")
NIGHT = Schedule(windows=[TimeWindow(start=time(18), end=time(6))])


@pytest.mark.parametrize(
    "local,expected",
    [
        (datetime(2026, 12, 21, 23, 0, tzinfo=CHI), True),
        (datetime(2026, 12, 22, 2, 0, tzinfo=CHI), True),
        (datetime(2026, 12, 22, 6, 0, tzinfo=CHI), False),
        (datetime(2026, 12, 22, 12, 0, tzinfo=CHI), False),
        (datetime(2026, 3, 8, 3, 30, tzinfo=CHI), True),  # spring-forward night
        (datetime(2026, 11, 1, 1, 30, tzinfo=CHI, fold=1), True),  # fall-back repeated hour
    ],
)
def test_overnight_schedule(local: datetime, expected: bool) -> None:
    assert NIGHT.is_active(local) is expected


def test_overnight_window_belongs_to_start_day() -> None:
    fri_night = Schedule(windows=[TimeWindow(days={"fri"}, start=time(22), end=time(4))])
    assert fri_night.is_active(datetime(2026, 12, 26, 2, 0, tzinfo=CHI))  # Sat 02:00
    assert not fri_night.is_active(datetime(2026, 12, 27, 2, 0, tzinfo=CHI))  # Sun 02:00


def test_schedule_converts_other_timezones_to_wall_clock() -> None:
    utc = ZoneInfo("UTC")
    # 03:00 UTC on Dec 22 is 21:00 Chicago on Dec 21: inside the night window.
    assert NIGHT.is_active(datetime(2026, 12, 22, 3, 0, tzinfo=utc), tz=CHI)
    # 15:00 UTC is 09:00 Chicago: outside.
    assert not NIGHT.is_active(datetime(2026, 12, 22, 15, 0, tzinfo=utc), tz=CHI)


def test_schedule_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        NIGHT.is_active(datetime(2026, 12, 21, 23, 0))


def test_window_with_equal_start_and_end_is_invalid() -> None:
    with pytest.raises(ValueError):
        TimeWindow(start=time(6), end=time(6))


def test_load_sites_resolves_template_and_overrides(tmp_path: Path) -> None:
    sites = load_sites(
        write_demo_config(tmp_path, overrides={"CON-01": {"min_duration_s": 10}}), TEMPLATES
    )
    rule = next(r for r in sites["construction-b"].rules if r.id == "CON-01")
    assert rule.min_duration_s == 10 and rule.zones == ["perimeter", "equipment_yard"]


def test_rule_zone_must_exist_on_camera(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown zone 'roof'"):
        load_sites(write_demo_config(tmp_path, extra_zone_in_rule="roof"), TEMPLATES)


def test_invalid_timezone_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="timezone"):
        load_sites(write_demo_config(tmp_path, timezone="Mars/Olympus"), TEMPLATES)


def test_config_error_names_file_and_message(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_sites(write_demo_config(tmp_path, overrides={"NOPE-9": {"min_score": 0.5}}), TEMPLATES)
    assert "construction-b.yaml" in str(exc.value)
    assert "NOPE-9" in str(exc.value)


def test_duplicate_rule_id_rejected(tmp_path: Path) -> None:
    sites_dir = write_demo_config(tmp_path, extra_zone_in_rule="perimeter")
    path = sites_dir / "construction-b.yaml"
    path.write_text(path.read_text().replace("X-01", "CON-01"), encoding="utf-8")
    with pytest.raises(ConfigError, match="duplicate rule id"):
        load_sites(sites_dir, TEMPLATES)


def test_empty_zone_list_rejected(tmp_path: Path) -> None:
    sites_dir = write_demo_config(tmp_path, overrides={"CON-02": {"zones": []}})
    with pytest.raises(ConfigError, match="zones"):
        load_sites(sites_dir, TEMPLATES)


def test_malformed_yaml_rejected(tmp_path: Path) -> None:
    sites_dir = write_demo_config(tmp_path)
    (sites_dir / "construction-b.yaml").write_text("a: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="construction-b.yaml"):
        load_sites(sites_dir, TEMPLATES)


def test_config_version_is_stable_and_changes_with_content(tmp_path: Path) -> None:
    a = load_sites(write_demo_config(_sub(tmp_path, "a")), TEMPLATES)["construction-b"]
    again = load_sites(write_demo_config(_sub(tmp_path, "b")), TEMPLATES)["construction-b"]
    other = load_sites(
        write_demo_config(_sub(tmp_path, "c"), overrides={"CON-01": {"min_score": 0.5}}), TEMPLATES
    )["construction-b"]
    assert len(a.config_version) == 12
    assert a.config_version == again.config_version
    assert a.config_version != other.config_version


def test_repo_demo_config_loads() -> None:
    sites = load_sites(Path("config/sites"), Path("config/rules/templates"))
    assert set(sites) == {"warehouse-a", "construction-b", "retail-c", "care-d"}
    assert {r.id for r in sites["retail-c"].rules} == {"RET-01", "RET-02"}
    care = sites["care-d"].rules[0]
    assert care.schedule is not None and care.schedule.windows[0].start == time(21)


def _sub(tmp_path: Path, name: str) -> Path:
    sub = tmp_path / name
    sub.mkdir()
    return sub


def _edit_site(sites_dir: Path, text: str) -> None:
    (sites_dir / "construction-b.yaml").write_text(
        (sites_dir / "construction-b.yaml").read_text() + text, encoding="utf-8"
    )


@pytest.mark.parametrize(
    "extra",
    [
        "overrides: [CON-01]\n",
        "overrides: {CON-01: 5}\n",
        "disabled_rules: 5\n",
        "disabled_rules: [[a]]\n",
        "extra_rules: [5]\n",
    ],
)
def test_malformed_sections_raise_config_error(tmp_path: Path, extra: str) -> None:
    sites_dir = write_demo_config(tmp_path)
    _edit_site(sites_dir, extra)
    with pytest.raises(ConfigError, match="construction-b.yaml"):
        load_sites(sites_dir, TEMPLATES)


def test_malformed_template_raises_config_error(tmp_path: Path) -> None:
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "construction.yaml").write_text("site_type: construction\nrules: [5]\n")
    with pytest.raises(ConfigError, match="construction.yaml"):
        load_sites(write_demo_config(tmp_path), templates)


def test_directory_like_timezone_raises_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="timezone"):
        load_sites(write_demo_config(tmp_path, timezone="America"), TEMPLATES)


def test_unquoted_time_rejected_with_hint(tmp_path: Path) -> None:
    sites_dir = write_demo_config(tmp_path)
    path = sites_dir / "construction-b.yaml"
    path.write_text(path.read_text().replace("'18:00'", "18:00"), encoding="utf-8")
    assert "start: 18:00" in path.read_text()
    with pytest.raises(ConfigError, match='quoted strings, e.g. start: "18:00"'):
        load_sites(sites_dir, TEMPLATES)
