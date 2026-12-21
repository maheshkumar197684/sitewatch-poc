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
        event(id=7),
        event(start_time=10**400),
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


def test_non_bool_flag_defaults_false_and_still_parses(caplog: pytest.LogCaptureFixture):
    u = parse_event_message(event(has_clip="yes", false_positive=1, has_snapshot=True))
    assert u is not None
    assert u.has_clip is False and u.false_positive is False and u.has_snapshot is True
    assert "skipping" not in caplog.text.lower()


def test_bad_zones_default_empty():
    for bad in ({}, "equipment_yard", 5):
        u = parse_event_message(event(current_zones=bad))
        assert u is not None and u.current_zones == []
    u = parse_event_message(event(current_zones=["perimeter", 3, None]))
    assert u is not None and u.current_zones == ["perimeter"]


def test_bad_end_time_becomes_none():
    for bad in ("abc", 10**400, True):
        u = parse_event_message(event(end_time=bad))
        assert u is not None and u.end_time is None


@pytest.mark.parametrize("bad", [float("nan"), -0.1, 1.5, "high", 10**400])
def test_bad_score_falls_back_to_top_score(bad: object):
    u = parse_event_message(event(score=bad, top_score=0.6))
    assert u is not None and u.score == 0.6 and u.top_score == 0.6


@pytest.mark.parametrize("bad", [float("nan"), 1.5, "x", 10**400])
def test_bad_top_score_falls_back_to_score(bad: object):
    u = parse_event_message(event(score=0.4, top_score=bad))
    assert u is not None and u.score == 0.4 and u.top_score == 0.4


def test_both_scores_bad_default_zero():
    u = parse_event_message(event(score=float("nan"), top_score="x"))
    assert u is not None and u.score == 0.0 and u.top_score == 0.0


def test_camera_fps_huge_negative_infinite_skipped():
    payload = (
        b'{"cameras": {"a": {"camera_fps": 1' + b"0" * 400 + b'}, "b": {"camera_fps": -1},'
        b' "c": {"camera_fps": Infinity}, "d": {"camera_fps": 2}}}'
    )
    assert parse_camera_fps(payload) == {"d": 2.0}
