"""Static checks: every Frigate profile relays each camera through go2rtc."""

import re
from pathlib import Path

import pytest

from tests.test_phone_profile import _load  # pyright: ignore[reportPrivateUsage]

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ["demo", "demo-phone", "live"]
VIDEO_ONLY = "#media=video"  # no audio is relayed
_PLACEHOLDER = re.compile(r"\{FRIGATE_RTSP_[A-Z0-9_]+\}")


@pytest.mark.parametrize("profile", PROFILES)
def test_go2rtc_streams_mirror_each_camera_detect_input(profile: str) -> None:
    doc = _load(ROOT / f"config/frigate/{profile}.yml")
    streams = doc["go2rtc"]["streams"]
    assert set(streams) == set(doc["cameras"])
    for name, cam in doc["cameras"].items():
        detect = [i["path"] for i in cam["ffmpeg"]["inputs"] if "detect" in i["roles"]]
        assert len(detect) == 1
        want = detect[0]
        assert want == f"rtsp://mediamtx:8554/{name}" or _PLACEHOLDER.fullmatch(want)
        src = streams[name]
        assert isinstance(src, str) and src.endswith(VIDEO_ONLY)
        assert src.removesuffix(VIDEO_ONLY) == want


@pytest.mark.parametrize("profile", PROFILES)
def test_go2rtc_block_has_no_literal_credentials(profile: str) -> None:
    streams = _load(ROOT / f"config/frigate/{profile}.yml")["go2rtc"]["streams"]
    for src in streams.values():
        assert "@" not in _PLACEHOLDER.sub("", src)
