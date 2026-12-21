"""Frigate MQTT adapter: the only place Frigate payload knowledge lives (with frigate_api)."""

import json
import logging
import math
from datetime import UTC, datetime
from typing import Any, Literal, NamedTuple, cast

from pydantic import BaseModel

logger = logging.getLogger(__name__)

_EVENT_TYPES = ("new", "update", "end")
_MAX_REPR = 200


class FrigateObjectUpdate(BaseModel):
    type: Literal["new", "update", "end"]
    event_id: str
    camera: str
    label: str
    score: float
    top_score: float
    current_zones: list[str]
    false_positive: bool
    start_time: datetime
    end_time: datetime | None
    has_snapshot: bool
    has_clip: bool


class MotionSignal(NamedTuple):
    camera: str
    active: bool


class _Invalid(Exception):
    """Raised internally when a payload field is unusable."""


def _short(payload: object) -> str:
    text = repr(payload)
    return text if len(text) <= _MAX_REPR else text[:_MAX_REPR] + "..."


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(f"{name} is not a number")
    return float(value)


def _score(value: object, name: str) -> float:
    number = _number(value, name)
    if math.isnan(number) or not 0.0 <= number <= 1.0:
        raise _Invalid(f"{name} out of range 0..1")
    return number


def _epoch(value: object, name: str) -> datetime:
    number = _number(value, name)
    try:
        return datetime.fromtimestamp(number, tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise _Invalid(f"{name} is not a valid epoch time") from exc


def _text(after: dict[str, Any], key: str) -> str:
    value = after.get(key)
    if not isinstance(value, str) or not value:
        raise _Invalid(f"missing or invalid {key}")
    return value


def _flag(after: dict[str, Any], key: str) -> bool:
    value = after.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise _Invalid(f"{key} is not a boolean")
    return value


def _zones(after: dict[str, Any]) -> list[str]:
    value = after.get("current_zones")
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(z, str) for z in cast(list[Any], value)):
        raise _Invalid("current_zones is not a list of strings")
    return list(cast(list[str], value))


def _build_update(data: dict[str, Any]) -> FrigateObjectUpdate:
    event_type = data.get("type")
    if event_type not in _EVENT_TYPES:
        raise _Invalid(f"unknown event type {_short(event_type)}")
    after = data.get("after")
    if not isinstance(after, dict):
        raise _Invalid("after is missing or not an object")
    after = cast(dict[str, Any], after)

    event_id = _text(after, "id")
    camera = _text(after, "camera")
    label = _text(after, "label")
    if after.get("start_time") is None:
        raise _Invalid("missing start_time")
    start_time = _epoch(after["start_time"], "start_time")
    end_raw = after.get("end_time")
    end_time = None if end_raw is None else _epoch(end_raw, "end_time")

    top_raw = after.get("top_score")
    top_score = 0.0 if top_raw is None else _score(top_raw, "top_score")
    score_raw = after.get("score")
    score = top_score if score_raw is None else _score(score_raw, "score")

    return FrigateObjectUpdate(
        type=event_type,
        event_id=event_id,
        camera=camera,
        label=label,
        score=score,
        top_score=top_score,
        current_zones=_zones(after),
        false_positive=_flag(after, "false_positive"),
        start_time=start_time,
        end_time=end_time,
        has_snapshot=_flag(after, "has_snapshot"),
        has_clip=_flag(after, "has_clip"),
    )


def parse_event_message(payload: bytes) -> FrigateObjectUpdate | None:
    """Parse a `frigate/events` message. Returns None (with a warning) if unusable."""
    try:
        data: object = json.loads(payload)
        if not isinstance(data, dict):
            raise _Invalid("payload is not a JSON object")
        return _build_update(cast(dict[str, Any], data))
    except (_Invalid, ValueError, RecursionError) as exc:
        # ValueError covers bad JSON and non-UTF-8 bytes (UnicodeDecodeError, JSONDecodeError)
        logger.warning("Frigate event skipping: %s; payload=%s", exc, _short(payload))
        return None


def parse_motion(topic: str, payload: bytes) -> MotionSignal | None:
    """Parse `frigate/<camera>/motion` with payload ON/OFF."""
    parts = topic.split("/")
    if len(parts) != 3 or parts[0] != "frigate" or parts[2] != "motion" or not parts[1]:
        return None
    try:
        text = payload.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if text not in ("ON", "OFF"):
        return None
    return MotionSignal(parts[1], text == "ON")


def parse_camera_fps(stats_payload: bytes) -> dict[str, float]:
    """Extract `cameras.<name>.camera_fps` from a `frigate/stats` message."""
    try:
        data: object = json.loads(stats_payload)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    cameras = cast(dict[str, Any], data).get("cameras")
    if not isinstance(cameras, dict):
        return {}
    result: dict[str, float] = {}
    for name, stats in cast(dict[str, Any], cameras).items():
        if not isinstance(stats, dict):
            continue
        fps = cast(dict[str, Any], stats).get("camera_fps")
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or math.isnan(fps):
            continue
        result[name] = float(fps)
    return result
