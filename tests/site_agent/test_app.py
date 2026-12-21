"""SiteAgent wiring: MQTT messages and ticks in, outbox items out (no broker, no HTTP)."""

import json
import logging
import shutil
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from sitewatch.clock import Clock, DemoClock
from sitewatch.contracts import Heartbeat, IncidentUpsert, MotionTriggerBatch, Verdict
from sitewatch.site_agent.agent import SiteAgent
from sitewatch.site_agent.config import load_sites
from sitewatch.site_agent.outbox import Outbox, OutboxItem
from tests.conftest import FakeClock
from tests.site_agent.conftest import NIGHT

FIXTURES = Path("tests/fixtures/frigate")
NOW = NIGHT
FAR_FUTURE = datetime(2100, 1, 1, tzinfo=UTC)
JPEG = b"\xff\xd8\xff\xe0fake-jpeg"
MP4 = b"\x00\x00\x00\x18ftypmp42fake"
EVENT_ID = "1766300000.123456-abc123"


class FakeMedia:
    def __init__(self, snapshot: bytes | None = JPEG, clip: bytes | None = MP4) -> None:
        self.snapshot_result = snapshot
        self.clip_result = clip
        self.snapshot_calls: list[str] = []
        self.clip_calls: list[tuple[str, datetime, datetime]] = []

    def snapshot(self, event_id: str) -> bytes | None:
        self.snapshot_calls.append(event_id)
        return self.snapshot_result

    def clip(self, camera: str, start: datetime, end: datetime) -> bytes | None:
        self.clip_calls.append((camera, start, end))
        return self.clip_result


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def event_for_camera(camera: str, name: str = "event_update_person_zone.json") -> bytes:
    data = json.loads(fixture(name))
    data["after"]["camera"] = camera
    data["before"]["camera"] = camera
    return json.dumps(data).encode()


def stats(**fps: float) -> bytes:
    return json.dumps({"cameras": {cam: {"camera_fps": v} for cam, v in fps.items()}}).encode()


def items(outbox: Outbox, kind: str, site_id: str | None = None) -> list[OutboxItem]:
    return [
        i
        for i in outbox.due(FAR_FUTURE, limit=1000)
        if i.kind == kind and (site_id is None or i.site_id == site_id)
    ]


def last_heartbeat(agent: SiteAgent, site_id: str) -> Heartbeat:
    beats = items(agent.outbox, "heartbeat", site_id)
    assert len(beats) == 1, beats
    return Heartbeat.model_validate_json(beats[0].body)


def incidents(outbox: Outbox) -> list[IncidentUpsert]:
    return [IncidentUpsert.model_validate_json(i.body) for i in items(outbox, "incident")]


@pytest.fixture
def config_root(tmp_path: Path) -> Path:
    shutil.copytree("config/sites", tmp_path / "sites")
    shutil.copytree("config/rules/templates", tmp_path / "templates")
    return tmp_path


@pytest.fixture
def sites_dir(config_root: Path) -> Path:
    return config_root / "sites"


@pytest.fixture
def templates_dir(config_root: Path) -> Path:
    return config_root / "templates"


@pytest.fixture
def outbox(tmp_path: Path) -> Outbox:
    return Outbox(tmp_path / "outbox.db")


@pytest.fixture
def media() -> FakeMedia:
    return FakeMedia()


def make_agent(
    sites_dir: Path,
    templates_dir: Path,
    outbox: Outbox,
    media: FakeMedia,
    clock: Clock,
    real_clock: Clock | None = None,
) -> SiteAgent:
    sites = load_sites(sites_dir, templates_dir)
    return SiteAgent(
        sites,
        dict.fromkeys(sites, clock),
        outbox,
        media,
        sites_dir=sites_dir,
        templates_dir=templates_dir,
        real_clock=real_clock,
    )


@pytest.fixture
def agent(
    sites_dir: Path, templates_dir: Path, outbox: Outbox, media: FakeMedia, clock: FakeClock
) -> SiteAgent:
    return make_agent(sites_dir, templates_dir, outbox, media, clock)


def set_site_override(sites_dir: Path, overrides: dict[str, Any]) -> None:
    path = sites_dir / "construction-b.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["overrides"] = overrides
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def raise_to_alert_and_close(agent: SiteAgent, clock: FakeClock) -> None:
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    clock.advance(6)  # CON-01 min_duration_s is 5
    agent.tick()
    agent.handle_message("frigate/events", fixture("event_end_person.json"))
    clock.advance(61)  # grouping window passes -> incident closes
    agent.tick()


# --- brief tests ---------------------------------------------------------------------


def test_person_event_becomes_outboxed_incident_and_snapshot(
    agent: SiteAgent, outbox: Outbox, media: FakeMedia
) -> None:
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    agent.tick()
    kinds = [i.kind for i in outbox.due(NOW)]
    assert "incident" in kinds and "snapshot" in kinds
    assert media.snapshot_calls == [EVENT_ID]
    [incident] = incidents(outbox)
    [snap] = items(outbox, "snapshot")
    assert snap.key == incident.incident_id and snap.body == JPEG
    assert snap.content_type == "image/jpeg" and snap.site_id == "construction-b"
    assert incident.verdict is Verdict.REVIEW
    assert items(outbox, "incident")[0].seq == incident.seq


def test_bad_yaml_keeps_last_good_config(agent: SiteAgent, sites_dir: Path) -> None:
    agent.tick()
    version = last_heartbeat(agent, "construction-b").config_version
    (sites_dir / "construction-b.yaml").write_text("template: [unclosed")
    agent.reload()
    hb = last_heartbeat(agent, "construction-b")
    assert hb.config_error and "construction-b.yaml" in hb.config_error
    assert hb.config_version == version
    other = last_heartbeat(agent, "warehouse-a")
    assert other.config_error and "construction-b.yaml" in other.config_error
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))  # still works
    assert any(i.kind == "incident" for i in agent.outbox.due(NOW))


def test_unknown_camera_ignored(
    agent: SiteAgent, outbox: Outbox, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        agent.handle_message("frigate/events", event_for_camera("garage_cam"))
        agent.handle_message("frigate/events", event_for_camera("garage_cam"))
        agent.handle_message("frigate/garage_cam/motion", b"ON")
    assert outbox.pending_count() == 0
    assert sum("garage_cam" in r.getMessage() for r in caplog.records) == 1


def test_motion_batch_flushed(agent: SiteAgent, outbox: Outbox, clock: FakeClock) -> None:
    first = clock.now()
    agent.handle_message("frigate/con_yard/motion", b"ON")
    agent.handle_message("frigate/con_yard/motion", b"OFF")
    clock.advance(31)
    second = clock.now()
    agent.handle_message("frigate/con_yard/motion", b"ON")
    agent.tick()
    assert items(outbox, "motion") == []
    clock.advance(10)
    agent.tick()
    [item] = items(outbox, "motion")
    batch = MotionTriggerBatch.model_validate_json(item.body)
    assert batch.site_id == "construction-b" and batch.camera == "con_yard"
    assert batch.trigger_times == [first, second]
    assert item.key == f"construction-b:con_yard:{first.isoformat()}"
    assert item.site_id == "construction-b" and item.content_type == "application/json"
    clock.advance(10)
    agent.tick()  # nothing new -> no empty batch
    assert len(items(outbox, "motion")) == 1


def test_camera_offline_when_fps_zero(agent: SiteAgent) -> None:
    agent.handle_message("frigate/stats", stats(con_yard=0.0, wh_dock=5.0))
    agent.tick()
    assert last_heartbeat(agent, "construction-b").cameras == {"con_yard": "offline"}
    assert last_heartbeat(agent, "warehouse-a").cameras == {"wh_dock": "online"}


def test_clip_enqueued_on_alert_close(
    agent: SiteAgent, outbox: Outbox, clock: FakeClock, media: FakeMedia
) -> None:
    raise_to_alert_and_close(agent, clock)
    final = incidents(outbox)[-1]
    assert final.verdict is Verdict.ALERT and final.ended_at is not None
    assert media.clip_calls == [("con_yard", final.started_at, final.ended_at)]
    [clip] = items(outbox, "clip")
    assert clip.key == final.incident_id and clip.body == MP4
    assert clip.content_type == "video/mp4"
    assert media.snapshot_calls == [EVENT_ID]  # one snapshot even though verdict was raised
    clock.advance(1)
    agent.tick()
    assert len(media.clip_calls) == 1


# --- media capture -------------------------------------------------------------------


def test_snapshot_retried_then_given_up(
    agent: SiteAgent,
    outbox: Outbox,
    clock: FakeClock,
    media: FakeMedia,
    caplog: pytest.LogCaptureFixture,
) -> None:
    media.snapshot_result = None
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    for _ in range(5):
        agent.tick()
        clock.advance(1)
    assert media.snapshot_calls == [EVENT_ID] * 3
    assert items(outbox, "snapshot") == []
    assert any(
        r.levelno == logging.WARNING and "snapshot" in r.getMessage() for r in caplog.records
    )


def test_snapshot_retry_succeeds(
    agent: SiteAgent, outbox: Outbox, clock: FakeClock, media: FakeMedia
) -> None:
    media.snapshot_result = None
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    agent.tick()
    media.snapshot_result = JPEG
    clock.advance(1)
    agent.tick()
    clock.advance(1)
    agent.tick()
    assert len(media.snapshot_calls) == 2
    assert len(items(outbox, "snapshot")) == 1


def test_clip_retried_then_given_up(
    agent: SiteAgent, outbox: Outbox, clock: FakeClock, media: FakeMedia
) -> None:
    media.clip_result = None
    raise_to_alert_and_close(agent, clock)
    for _ in range(4):
        clock.advance(1)
        agent.tick()
    assert len(media.clip_calls) == 3
    assert items(outbox, "clip") == []


def test_no_media_for_dismissed_incident(
    agent: SiteAgent, outbox: Outbox, clock: FakeClock, media: FakeMedia
) -> None:
    agent.handle_message("frigate/events", fixture("event_new_bird.json"))
    agent.tick()
    data = json.loads(fixture("event_new_bird.json"))
    data["type"] = "end"
    agent.handle_message("frigate/events", json.dumps(data).encode())
    clock.advance(61)
    agent.tick()
    final = incidents(outbox)[-1]
    assert final.verdict is Verdict.DISMISSED and final.ended_at is not None
    assert media.snapshot_calls == [] and media.clip_calls == []
    assert items(outbox, "clip") == [] and items(outbox, "snapshot") == []


def test_clip_window_uses_frigate_real_time_under_demo_clock(
    sites_dir: Path, templates_dir: Path, outbox: Outbox, media: FakeMedia
) -> None:
    real = FakeClock(datetime(2026, 12, 21, 15, 0, tzinfo=UTC))
    demo = DemoClock(NIGHT.tzinfo, time(23, 0), real=real)  # type: ignore[arg-type]
    agent = make_agent(sites_dir, templates_dir, outbox, media, demo, real_clock=real)
    real_start = real.now()
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    real.advance(6)
    agent.tick()
    agent.handle_message("frigate/events", fixture("event_end_person.json"))
    real_end = real.now()
    real.advance(61)
    agent.tick()
    final = incidents(outbox)[-1]
    assert final.demo_time and final.ended_at is not None
    [(camera, start, end)] = media.clip_calls
    assert camera == "con_yard"
    assert abs((start - real_start).total_seconds()) < 1
    assert abs((end - real_end).total_seconds()) < 1


# --- heartbeats and camera status ----------------------------------------------------


def test_heartbeat_immediately_then_every_30_s(agent: SiteAgent, clock: FakeClock) -> None:
    agent.tick()
    first = last_heartbeat(agent, "construction-b")
    assert first.sent_at == NOW and first.config_error is None
    assert first.config_version == agent.sites["construction-b"].config_version
    clock.advance(29)
    agent.tick()
    assert last_heartbeat(agent, "construction-b").sent_at == NOW
    clock.advance(1)
    agent.tick()
    assert last_heartbeat(agent, "construction-b").sent_at == NOW + timedelta(seconds=30)


def test_cameras_offline_before_any_stats(agent: SiteAgent) -> None:
    agent.tick()
    assert last_heartbeat(agent, "construction-b").cameras == {"con_yard": "offline"}


def test_frigate_unavailable_makes_cameras_offline(agent: SiteAgent, clock: FakeClock) -> None:
    agent.handle_message("frigate/stats", stats(con_yard=5.0))
    agent.handle_message("frigate/available", b"offline")
    agent.tick()
    assert last_heartbeat(agent, "construction-b").cameras == {"con_yard": "offline"}
    agent.handle_message("frigate/available", b"online")
    clock.advance(30)
    agent.tick()
    assert last_heartbeat(agent, "construction-b").cameras == {"con_yard": "online"}


def test_stale_stats_make_cameras_offline(agent: SiteAgent, clock: FakeClock) -> None:
    agent.handle_message("frigate/stats", stats(con_yard=5.0))
    agent.tick()
    assert last_heartbeat(agent, "construction-b").cameras == {"con_yard": "online"}
    clock.advance(91)
    agent.tick()
    assert last_heartbeat(agent, "construction-b").cameras == {"con_yard": "offline"}


# --- hot reload ----------------------------------------------------------------------


def test_reload_success_clears_error_and_applies_new_rules(
    agent: SiteAgent, sites_dir: Path, outbox: Outbox
) -> None:
    good = (sites_dir / "construction-b.yaml").read_text(encoding="utf-8")
    old_version = agent.sites["construction-b"].config_version
    (sites_dir / "construction-b.yaml").write_text("template: [unclosed")
    agent.reload()
    assert last_heartbeat(agent, "construction-b").config_error
    (sites_dir / "construction-b.yaml").write_text(good, encoding="utf-8")
    set_site_override(sites_dir, {"CON-01": {"min_duration_s": 0}})
    agent.reload()
    hb = last_heartbeat(agent, "construction-b")
    assert hb.config_error is None and hb.config_version != old_version
    assert last_heartbeat(agent, "warehouse-a").config_error is None
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    [incident] = incidents(outbox)
    assert incident.verdict is Verdict.ALERT  # default min_duration_s 5 would give REVIEW


def test_added_site_needs_restart(
    agent: SiteAgent, sites_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    site = yaml.safe_load((sites_dir / "care-d.yaml").read_text(encoding="utf-8"))
    site.update(
        site_id="care-e", name="Care E", cameras=[{"name": "e_exit", "zones": ["exit_door"]}]
    )
    (sites_dir / "care-e.yaml").write_text(yaml.safe_dump(site), encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        agent.reload()
        agent.reload()
    assert sum("restart required" in r.getMessage() for r in caplog.records) == 1
    assert "care-e" not in agent.sites
    assert items(agent.outbox, "heartbeat", "care-e") == []
    assert last_heartbeat(agent, "care-d").config_error is None


def test_removed_site_needs_restart_and_keeps_running(
    agent: SiteAgent, sites_dir: Path, outbox: Outbox, caplog: pytest.LogCaptureFixture
) -> None:
    (sites_dir / "construction-b.yaml").unlink()
    with caplog.at_level(logging.WARNING):
        agent.reload()
    assert any("restart required" in r.getMessage() for r in caplog.records)
    assert "construction-b" in agent.sites
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    assert len(incidents(outbox)) == 1


def test_duplicate_camera_across_sites_rejected(
    sites_dir: Path, templates_dir: Path, outbox: Outbox, media: FakeMedia, clock: FakeClock
) -> None:
    sites = load_sites(sites_dir, templates_dir)
    dup = sites["warehouse-a"].model_copy(
        update={"cameras": [*sites["warehouse-a"].cameras, *sites["construction-b"].cameras]}
    )
    with pytest.raises(ValueError, match="con_yard"):
        SiteAgent(
            {**sites, "warehouse-a": dup},
            dict.fromkeys(sites, clock),
            outbox,
            media,
            sites_dir=sites_dir,
            templates_dir=templates_dir,
        )


def test_duplicate_camera_on_reload_is_a_config_error(agent: SiteAgent, sites_dir: Path) -> None:
    path = sites_dir / "warehouse-a.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["cameras"].append({"name": "con_yard", "zones": ["perimeter"]})
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    agent.reload()
    error = last_heartbeat(agent, "construction-b").config_error
    assert error and "con_yard" in error


# --- robustness ----------------------------------------------------------------------


GARBAGE = [b"", b"\xff\xfe\x00", b"null", b"[]", b"{}", b'{"cameras": 5}', b"9" * 5000]
TOPICS = [
    "frigate/events",
    "frigate/con_yard/motion",
    "frigate/stats",
    "frigate/available",
    "frigate/unknown/motion",
    "frigate/whatever",
    "",
]


def test_garbage_on_every_topic_never_raises(agent: SiteAgent, outbox: Outbox) -> None:
    for topic in TOPICS:
        for payload in GARBAGE:
            agent.handle_message(topic, payload)
    agent.tick()
    assert items(outbox, "incident") == []


def test_tick_and_handle_message_survive_internal_errors(
    agent: SiteAgent, outbox: Outbox, media: FakeMedia, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_event_id: str) -> bytes | None:
        raise RuntimeError("frigate exploded")

    monkeypatch.setattr(media, "snapshot", boom)
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    agent.tick()  # must not raise
    assert last_heartbeat(agent, "warehouse-a")  # other sites still got their heartbeat

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(outbox, "enqueue", broken)
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    agent.tick()


def test_reload_never_raises(
    agent: SiteAgent, monkeypatch: pytest.MonkeyPatch, outbox: Outbox
) -> None:
    def boom(*_a: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr("sitewatch.site_agent.agent.load_sites", boom)
    agent.reload()
    assert last_heartbeat(agent, "construction-b").config_error
