import json
import logging
from pathlib import Path
from typing import Any

import pytest

from sitewatch.site_agent.frigate_adapter import (
    MotionSignal,
    parse_camera_fps,
    parse_event_message,
    parse_motion,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "frigate"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def event(**after: Any) -> bytes:
    base: dict[str, Any] = {
        "id": "e1",
        "camera": "con_yard",
        "label": "person",
        "start_time": 1766300000.0,
        "top_score": 0.8,
        "score": 0.8,
    }
    base.update(after)
    return json.dumps({"type": "update", "after": base}).encode()


def test_parses_new_person():
    u = parse_event_message(fixture("event_new_person.json"))
    assert u is not None
    assert (u.type, u.camera, u.label) == ("new", "con_yard", "person")
    assert u.start_time.tzinfo is not None and 0 <= u.top_score <= 1
    assert u.end_time is None


def test_end_event_has_end_time_and_clip():
    u = parse_event_message(fixture("event_end_person.json"))
    assert u is not None and u.type == "end"
    assert u.end_time is not None and u.end_time > u.start_time
    assert u.has_clip and u.has_snapshot


def test_bird_label():
    u = parse_event_message(fixture("event_new_bird.json"))
    assert u is not None and u.label == "bird"


def test_update_carries_zones():
    u = parse_event_message(fixture("event_update_person_zone.json"))
    assert u is not None and u.current_zones == ["equipment_yard"]


def test_missing_zones_and_null_score_tolerated():
    u = parse_event_message(fixture("event_missing_zones.json"))
    assert u is not None
    assert u.current_zones == [] and u.score == u.top_score


def test_null_score_and_top_score_default_to_zero():
    u = parse_event_message(event(score=None, top_score=None))
    assert u is not None and u.score == 0.0 and u.top_score == 0.0


def test_future_fields_ignored():
    assert parse_event_message(fixture("event_future_fields.json")) is not None


@pytest.mark.parametrize("payload", [b"", b"not json", b'{"after": {}}', b'{"type":"new"}', b"[]"])
def test_garbage_returns_none(payload: bytes, caplog: pytest.LogCaptureFixture):
    assert parse_event_message(payload) is None
    assert "skipping" in caplog.text.lower()


@pytest.mark.parametrize(
    "payload",
    [
        b"\xff\xfe\x00garbage",
        b"[" * 100000,
        b'{"type":"new","after":[1,2]}',
        b'{"type":"bogus","after":{"id":"e","camera":"c","label":"person","start_time":1.0}}',
        event(start_time="abc"),
        event(score=float("nan")),
        event(score=-0.1),
        event(top_score=1.5),
        event(score="high"),
        event(current_zones="equipment_yard"),
        event(id=7),
    ],
)
def test_malformed_never_raises(payload: bytes, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING):
        assert parse_event_message(payload) is None
    assert "skipping" in caplog.text.lower()
    assert all(len(r.getMessage()) < 600 for r in caplog.records)


def test_parse_motion():
    assert parse_motion("frigate/wh_dock/motion", b"ON") == MotionSignal("wh_dock", True)
    assert parse_motion("frigate/wh_dock/motion", b"OFF\n") == MotionSignal("wh_dock", False)
    assert parse_motion("frigate/wh_dock/motion", b"weird") is None
    assert parse_motion("frigate/events", b"ON") is None


@pytest.mark.parametrize(
    "topic", ["frigate//motion", "frigate/a/b/motion", "other/cam/motion", "frigate/cam/detect"]
)
def test_parse_motion_rejects_bad_topics(topic: str):
    assert parse_motion(topic, b"ON") is None


def test_parse_motion_non_utf8_payload():
    assert parse_motion("frigate/cam/motion", b"\xff\xfe") is None


def test_parse_camera_fps():
    payload = json.dumps(
        {"cameras": {"a": {"camera_fps": 5.1}, "b": {"camera_fps": 0}, "c": {"camera_fps": "x"}}}
    ).encode()
    assert parse_camera_fps(payload) == {"a": 5.1, "b": 0.0}


@pytest.mark.parametrize(
    "payload",
    [b"", b"\xff", b"[]", b'{"cameras": []}', b'{"cameras": {"a": 3}}', b'{"cameras": {"a": {}}}'],
)
def test_parse_camera_fps_garbage(payload: bytes):
    assert parse_camera_fps(payload) == {}


def test_parse_camera_fps_deeply_nested_json():
    assert parse_camera_fps(b"[" * 100000) == {}
