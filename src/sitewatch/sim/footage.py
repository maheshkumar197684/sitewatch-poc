"""Footage manifest and per-clip ground-truth labels.

`simulator/footage/manifest.yaml` lists clips; `simulator/footage/labels/<clip stem>.yaml`
holds each clip's labelled events. See `simulator/footage/README.md` for the schema.
Every loader error is a `FootageError` naming the file and the offending entry.
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal, cast

import yaml

ALLOWED_LICENCES: Final = frozenset({"self-recorded", "pexels", "pixabay", "cc0"})
DEMO_CAMERAS: Final = frozenset({"wh_dock", "con_yard", "ret_entrance", "care_exit"})
KINDS: Final = ("real", "noise")
EXPECTED: Final = ("ALERT", "REVIEW", "DISMISSED")

Kind = Literal["real", "noise"]
Expected = Literal["ALERT", "REVIEW", "DISMISSED"]


class FootageError(ValueError):
    """The manifest or a label file is invalid."""


@dataclass(frozen=True)
class Clip:
    file: str
    camera: str
    description: str
    licence: str
    source_url: str
    labels_dir: Path = field(default=Path("labels"), compare=False)

    @property
    def stem(self) -> str:
        return PurePosixPath(self.file).stem


@dataclass(frozen=True)
class Manifest:
    clips: list[Clip]


@dataclass(frozen=True)
class LabelEvent:
    id: str
    kind: Kind
    description: str
    start_s: float
    end_s: float
    expected: Expected
    alert_due_s: float | None


@dataclass(frozen=True)
class Labels:
    events: list[LabelEvent]


@dataclass(frozen=True)
class RunEntry:
    clip: str
    camera: str
    wall_start: datetime

    def to_json(self) -> dict[str, str]:
        return {"clip": self.clip, "camera": self.camera, "wall_start": self.wall_start.isoformat()}


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise FootageError(f"{path}: cannot read ({exc.strerror})") from None
    except yaml.YAMLError as exc:
        raise FootageError(f"{path}: invalid YAML ({exc})") from None
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FootageError(f"{path}: top level must be a mapping")
    return cast(dict[str, Any], raw)


def _str(entry: dict[str, Any], key: str, where: str, *, allow_empty: bool = False) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise FootageError(f"{where}: '{key}' must be a non-empty string")
    return value


def _num(entry: dict[str, Any], key: str, where: str, *, optional: bool = False) -> float | None:
    value = entry.get(key)
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FootageError(f"{where}: '{key}' must be a number")
    number = float(value)
    if number < 0 or number != number or number == float("inf"):
        raise FootageError(f"{where}: '{key}' must be a finite number >= 0")
    return number


def _list(doc: dict[str, Any], key: str, path: Path) -> list[dict[str, Any]]:
    items = doc.get(key)
    if items is None:
        return []
    if not isinstance(items, list):
        raise FootageError(f"{path}: '{key}' must be a list")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(cast(list[Any], items)):
        if not isinstance(item, dict):
            raise FootageError(f"{path}: {key}[{i}] must be a mapping")
        out.append(cast(dict[str, Any], item))
    return out


def _clip_file(value: str, where: str) -> str:
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts or "\\" in value or p.suffix.lower() != ".mp4":
        raise FootageError(f"{where}: 'file' must be a relative .mp4 path inside the clips dir")
    return value


def load_manifest(path: Path) -> Manifest:
    doc = _read_yaml(path)
    labels_dir = path.parent / "labels"
    clips: list[Clip] = []
    seen: set[str] = set()
    for i, entry in enumerate(_list(doc, "clips", path)):
        where = f"{path}: clips[{i}]"
        file = _clip_file(_str(entry, "file", where), where)
        camera = _str(entry, "camera", where)
        licence = _str(entry, "licence", where)
        if camera not in DEMO_CAMERAS:
            raise FootageError(
                f"{where}: unknown camera {camera!r}; expected one of {sorted(DEMO_CAMERAS)}"
            )
        if licence not in ALLOWED_LICENCES:
            raise FootageError(
                f"{where}: licence {licence!r} not allowed; expected one of "
                f"{sorted(ALLOWED_LICENCES)}"
            )
        source_url = _str(entry, "source_url", where, allow_empty=licence == "self-recorded")
        if file in seen:
            raise FootageError(f"{where}: duplicate clip file {file!r}")
        seen.add(file)
        clips.append(
            Clip(
                file=file,
                camera=camera,
                description=_str(entry, "description", where),
                licence=licence,
                source_url=source_url,
                labels_dir=labels_dir,
            )
        )
    return Manifest(clips=clips)


def load_labels(clip: Clip) -> Labels:
    path = clip.labels_dir / f"{clip.stem}.yaml"
    doc = _read_yaml(path)
    events: list[LabelEvent] = []
    ids: set[str] = set()
    for i, entry in enumerate(_list(doc, "events", path)):
        where = f"{path}: events[{i}]"
        event_id = _str(entry, "id", where)
        kind = entry.get("kind")
        if kind not in KINDS:
            raise FootageError(f"{where}: 'kind' must be one of {list(KINDS)}")
        expected = entry.get("expected")
        if expected not in EXPECTED:
            raise FootageError(f"{where}: 'expected' must be one of {list(EXPECTED)}")
        start_s = cast(float, _num(entry, "start_s", where))
        end_s = cast(float, _num(entry, "end_s", where))
        if end_s <= start_s:
            raise FootageError(f"{where}: end_s ({end_s}) must be greater than start_s ({start_s})")
        alert_due_s = _num(entry, "alert_due_s", where, optional=True)
        if kind == "real" and alert_due_s is None:
            raise FootageError(f"{where}: a real event needs alert_due_s")
        if alert_due_s is not None and alert_due_s < start_s:
            raise FootageError(f"{where}: alert_due_s must not be before start_s")
        if event_id in ids:
            raise FootageError(f"{where}: duplicate event id {event_id!r}")
        ids.add(event_id)
        events.append(
            LabelEvent(
                id=event_id,
                kind=kind,
                description=_str(entry, "description", where),
                start_s=start_s,
                end_s=end_s,
                expected=expected,
                alert_due_s=alert_due_s,
            )
        )
    return Labels(events=events)
