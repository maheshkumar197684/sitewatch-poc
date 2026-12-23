"""Static checks shared by every Frigate profile config (R49: no recognition features)."""

from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PROFILES = sorted((ROOT / "config/frigate").glob("*.yml"))

# Recognition / enrichment features Frigate 0.18.4 offers. Each must be present and false, not
# merely absent (absent = Frigate's default, which a future release could change).
DISABLED = [
    ("audio",),
    ("face_recognition",),
    ("lpr",),
    ("semantic_search",),
    ("audio_transcription",),
    ("classification", "bird"),
    ("objects", "genai"),
    ("review", "genai"),
]
# Per-camera keys that could switch a feature back on for one camera.
CAMERA_FEATURES = ("audio", "face_recognition", "lpr", "audio_transcription", "genai")


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _enabled(node: Any) -> Any:
    assert isinstance(node, dict)
    return cast(dict[str, Any], node).get("enabled")


def test_all_profiles_found() -> None:
    assert {p.stem for p in PROFILES} >= {"demo", "demo-phone", "live"}


@pytest.mark.parametrize("path", PROFILES, ids=lambda p: p.stem)
@pytest.mark.parametrize("keys", DISABLED, ids=".".join)
def test_feature_explicitly_disabled(path: Path, keys: tuple[str, ...]) -> None:
    node: dict[str, Any] = _load(path)
    for key in keys:
        assert key in node, f"{path.name}: {'.'.join(keys)} missing"
        node = node[key]
    assert _enabled(node) is False, f"{path.name}: {'.'.join(keys)}.enabled must be false"


@pytest.mark.parametrize("path", PROFILES, ids=lambda p: p.stem)
def test_no_genai_provider(path: Path) -> None:
    # 0.18 `genai` is a map of named providers; an empty map means none is configured.
    assert _load(path)["genai"] == {}


@pytest.mark.parametrize("path", PROFILES, ids=lambda p: p.stem)
def test_no_camera_reenables_a_feature(path: Path) -> None:
    for name, cam in _load(path)["cameras"].items():
        for key in CAMERA_FEATURES:
            if key in cam:
                assert _enabled(cam[key]) is False, f"{path.name}: {name}.{key}"
        for parent in ("objects", "review"):
            section: dict[str, Any] = cam.get(parent) or {}
            if "genai" in section:
                assert _enabled(section["genai"]) is False, f"{path.name}: {name}.{parent}.genai"
