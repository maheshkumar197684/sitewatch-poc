from pathlib import Path

import pytest

from sitewatch.sim.footage import (
    ALLOWED_LICENCES,
    DEMO_CAMERAS,
    Clip,
    FootageError,
    load_labels,
    load_manifest,
)

GOOD_CLIP = """
clips:
  - file: con_yard_intruder.mp4
    camera: con_yard
    description: Person walks the fence
    licence: self-recorded
    source_url: ""
"""

GOOD_LABELS = """
events:
  - id: e1
    kind: real
    description: Person at fence
    start_s: 12
    end_s: 41.5
    expected: ALERT
    alert_due_s: 20.0
  - id: n1
    kind: noise
    description: Headlights
    start_s: 50
    end_s: 54
    expected: DISMISSED
    alert_due_s: null
"""


def test_manifest_and_labels_valid() -> None:
    m = load_manifest(Path("simulator/footage/manifest.yaml"))
    for clip in m.clips:
        assert clip.licence in ALLOWED_LICENCES and clip.camera in DEMO_CAMERAS
        labels = load_labels(clip)
        assert all(e.end_s > e.start_s for e in labels.events)
        assert all(e.alert_due_s is not None for e in labels.events if e.kind == "real")


def _manifest(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "manifest.yaml"
    path.write_text(text, encoding="utf-8")
    (tmp_path / "labels").mkdir(exist_ok=True)
    return path


def _clip(tmp_path: Path, labels: str) -> Clip:
    m = load_manifest(_manifest(tmp_path, GOOD_CLIP))
    (tmp_path / "labels" / "con_yard_intruder.yaml").write_text(labels, encoding="utf-8")
    return m.clips[0]


def test_good_manifest_and_labels_load(tmp_path: Path) -> None:
    clip = _clip(tmp_path, GOOD_LABELS)
    assert clip.camera == "con_yard" and clip.stem == "con_yard_intruder"
    events = load_labels(clip).events
    assert [e.id for e in events] == ["e1", "n1"]
    assert events[0].alert_due_s == 20.0 and events[1].alert_due_s is None
    assert events[0].start_s == 12.0 and isinstance(events[0].start_s, float)


def test_empty_manifest_is_valid(tmp_path: Path) -> None:
    assert load_manifest(_manifest(tmp_path, "clips: []\n")).clips == []
    assert load_manifest(_manifest(tmp_path, "# nothing yet\n")).clips == []


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("licence: self-recorded", "licence: youtube", "licence 'youtube' not allowed"),
        ("camera: con_yard", "camera: lobby", "unknown camera 'lobby'"),
        ("file: con_yard_intruder.mp4", "file: ../escape.mp4", "relative .mp4 path"),
        ("file: con_yard_intruder.mp4", "file: clip.mov", "relative .mp4 path"),
        ("description: Person walks the fence", "description: ''", "'description'"),
        (
            'licence: self-recorded\n    source_url: ""',
            'licence: pexels\n    source_url: ""',
            "source_url",
        ),
    ],
)
def test_bad_manifest_entries(tmp_path: Path, old: str, new: str, message: str) -> None:
    assert old in GOOD_CLIP
    with pytest.raises(FootageError, match=message):
        load_manifest(_manifest(tmp_path, GOOD_CLIP.replace(old, new)))


def test_duplicate_clip_rejected(tmp_path: Path) -> None:
    doubled = GOOD_CLIP + GOOD_CLIP.split("clips:\n", 1)[1]
    with pytest.raises(FootageError, match="duplicate clip"):
        load_manifest(_manifest(tmp_path, doubled))


def test_manifest_not_a_list(tmp_path: Path) -> None:
    with pytest.raises(FootageError, match="'clips' must be a list"):
        load_manifest(_manifest(tmp_path, "clips: nope\n"))


def test_manifest_invalid_yaml(tmp_path: Path) -> None:
    with pytest.raises(FootageError, match="invalid YAML"):
        load_manifest(_manifest(tmp_path, "clips: [\n"))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("end_s: 41.5", "end_s: 12", "end_s .* must be greater than start_s"),
        ("end_s: 41.5", "end_s: 3", "end_s .* must be greater than start_s"),
        ("alert_due_s: 20.0", "alert_due_s: null", "real event needs alert_due_s"),
        ("alert_due_s: 20.0", "alert_due_s: 5", "alert_due_s must not be before start_s"),
        ("kind: real", "kind: maybe", "'kind' must be one of"),
        ("expected: ALERT", "expected: PANIC", "'expected' must be one of"),
        ("start_s: 12", "start_s: -1", "finite number >= 0"),
        ("start_s: 12", "start_s: true", "'start_s' must be a number"),
        ("id: n1", "id: e1", "duplicate event id"),
    ],
)
def test_bad_labels(tmp_path: Path, old: str, new: str, message: str) -> None:
    assert old in GOOD_LABELS
    clip = _clip(tmp_path, GOOD_LABELS.replace(old, new, 1))
    with pytest.raises(FootageError, match=message):
        load_labels(clip)


def test_real_event_without_alert_due_key(tmp_path: Path) -> None:
    clip = _clip(tmp_path, GOOD_LABELS.replace("    alert_due_s: 20.0\n", "", 1))
    with pytest.raises(FootageError, match="real event needs alert_due_s"):
        load_labels(clip)


def test_missing_label_file(tmp_path: Path) -> None:
    clip = load_manifest(_manifest(tmp_path, GOOD_CLIP)).clips[0]
    with pytest.raises(FootageError, match="cannot read"):
        load_labels(clip)
