"""Static checks on the iPhone live-camera profile and compose wiring."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PHONE = ROOT / "config/frigate/demo-phone.yml"


class _Loader(yaml.SafeLoader):
    """Tolerates compose's `!override` / `!reset` tags."""


def _tag(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]


_Loader.add_multi_constructor("!", _tag)


def _load(path: Path) -> dict[str, Any]:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506


def test_phone_profile_has_at_most_four_cameras() -> None:
    assert len(_load(PHONE)["cameras"]) <= 4


def test_care_exit_input_is_env_substitution_over_tcp() -> None:
    cam = _load(PHONE)["cameras"]["care_exit"]
    inputs = cam["ffmpeg"]["inputs"]
    assert [i["path"] for i in inputs] == ["{FRIGATE_RTSP_PHONE}"]
    assert set(inputs[0]["roles"]) == {"detect", "record"}
    assert (
        "tcp" in cam["ffmpeg"]["input_args"] or cam["ffmpeg"]["input_args"] == "preset-rtsp-generic"
    )


def test_other_cameras_unchanged_from_demo() -> None:
    demo = _load(ROOT / "config/frigate/demo.yml")["cameras"]
    phone = _load(PHONE)["cameras"]
    for name in ("wh_dock", "con_yard", "ret_entrance"):
        assert phone[name] == demo[name]
    assert set(phone) == set(demo)


def test_record_preset_not_shadowed_per_camera() -> None:
    doc = _load(PHONE)
    assert doc["ffmpeg"]["output_args"]["record"] == "preset-record-generic"
    for name, cam in doc["cameras"].items():
        out = (cam.get("ffmpeg") or {}).get("output_args") or {}
        assert "record" not in out, name
        assert "record" not in cam, name


def test_detect_and_retention_match_demo() -> None:
    demo, phone = _load(ROOT / "config/frigate/demo.yml"), _load(PHONE)
    assert phone["detect"] == {"enabled": True, "width": 640, "height": 360, "fps": 5}
    for key in ("record", "detect", "snapshots", "objects", "mqtt", "detectors", "version"):
        assert phone[key] == demo[key]
    assert phone["record"]["motion"]["days"] == 1


def test_zone_names_match_site_config() -> None:
    site = _load(ROOT / "config/sites/care-d.yaml")
    wanted = next(c for c in site["cameras"] if c["name"] == "care_exit")["zones"]
    assert sorted(_load(PHONE)["cameras"]["care_exit"]["zones"]) == sorted(wanted)


def test_zone_coordinates_use_frigate_018_format() -> None:
    zones = _load(PHONE)["cameras"]["care_exit"]["zones"]
    for zone in zones.values():
        assert "1.000" not in zone["coordinates"]


def test_phone_yml_documents_switching_and_tuning() -> None:
    text = PHONE.read_text(encoding="utf-8")
    assert "FRIGATE_PROFILE=demo-phone" in text
    assert "docker compose --profile demo up -d" in text
    assert "720p" in text


def test_no_credentialed_rtsp_url_in_committed_yaml() -> None:
    pattern = re.compile(r"rtsp://[^\s/]*@", re.IGNORECASE)
    skip = {".venv", ".git", "node_modules", ".superpowers"}
    for path in [*ROOT.rglob("*.yml"), *ROOT.rglob("*.yaml")]:
        if skip & set(path.relative_to(ROOT).parts):
            continue
        assert not pattern.search(path.read_text(encoding="utf-8")), path


def test_compose_passes_phone_url_with_empty_default() -> None:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "FRIGATE_RTSP_PHONE: ${FRIGATE_RTSP_PHONE:-}" in text
    assert "SIM_SKIP_CAMERAS: ${SIM_SKIP_CAMERAS:-}" in text


def test_zones_override_mounts_writable_copy() -> None:
    doc = _load(ROOT / "docker-compose.zones.yml")
    vols = doc["services"]["frigate"]["volumes"]
    assert any(
        isinstance(v, str) and "frigate-edit/config.yml" in v and v.endswith(":/config/config.yml")
        for v in vols
    )


def test_gitignore_has_mp4() -> None:
    assert "*.mp4" in (ROOT / ".gitignore").read_text().splitlines()


@pytest.mark.parametrize("name", ["FRIGATE_RTSP_PHONE", "SIM_SKIP_CAMERAS", "demo-phone"])
def test_env_example_documents(name: str) -> None:
    assert name in (ROOT / ".env.example").read_text(encoding="utf-8")
