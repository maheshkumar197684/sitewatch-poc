import json
import shutil
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sitewatch.sim import cli, run
from sitewatch.sim.footage import DEMO_CAMERAS, Manifest, RunEntry, load_manifest
from sitewatch.sim.prepare import prepare_command, synth_command
from sitewatch.sim.run import Item, SimError, plan

MANIFEST = """
clips:
  - {file: a.mp4, camera: con_yard, description: a, licence: cc0, source_url: "https://x"}
  - {file: b.mp4, camera: con_yard, description: b, licence: cc0, source_url: "https://x"}
  - {file: c.mp4, camera: wh_dock, description: c, licence: pexels, source_url: "https://x"}
"""


def _manifest(tmp_path: Path) -> Manifest:
    path = tmp_path / "manifest.yaml"
    path.write_text(MANIFEST, encoding="utf-8")
    return load_manifest(path)


def test_plan_falls_back_to_synth_clips_when_manifest_empty(tmp_path: Path) -> None:
    for camera in DEMO_CAMERAS:
        (tmp_path / f"{camera}_synth.mp4").write_bytes(b"x")
    playlists = plan(Manifest(clips=[]), tmp_path)
    assert set(playlists) == DEMO_CAMERAS
    assert playlists["care_exit"] == [
        Item("care_exit_synth.mp4", "care_exit", tmp_path / "care_exit_synth.mp4")
    ]


def test_plan_synth_skips_missing_camera_but_needs_one(tmp_path: Path) -> None:
    with pytest.raises(SimError, match="sitewatch-sim synth"):
        plan(Manifest(clips=[]), tmp_path)
    (tmp_path / "wh_dock_synth.mp4").write_bytes(b"x")
    assert set(plan(Manifest(clips=[]), tmp_path)) == {"wh_dock"}


def test_plan_manifest_groups_by_camera_and_checks_files(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    with pytest.raises(SimError, match=r"clips missing .*a\.mp4, b\.mp4, c\.mp4"):
        plan(manifest, tmp_path)
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        (tmp_path / name).write_bytes(b"x")
    playlists = plan(manifest, tmp_path)
    assert [i.name for i in playlists["con_yard"]] == ["a.mp4", "b.mp4"]
    assert [i.name for i in playlists["wh_dock"]] == ["c.mp4"]
    assert plan(manifest, tmp_path, only="b.mp4") == {
        "con_yard": [Item("b.mp4", "con_yard", tmp_path / "b.mp4")]
    }
    with pytest.raises(SimError, match="not in the plan"):
        plan(manifest, tmp_path, only="zzz.mp4")


def test_plan_synth_flag_overrides_manifest(tmp_path: Path) -> None:
    (tmp_path / "con_yard_synth.mp4").write_bytes(b"x")
    assert set(plan(_manifest(tmp_path), tmp_path, synth=True)) == {"con_yard"}


def test_commands() -> None:
    url = run.camera_url("rtsp://mediamtx:8554/", "wh_dock")
    assert url == "rtsp://mediamtx:8554/wh_dock"
    once = run.once_command(Path("a.mp4"), url)
    assert once[-7:] == ["-c", "copy", "-f", "rtsp", "-rtsp_transport", "tcp", url]
    assert "-re" in once and "-stream_loop" not in once
    loop = run.loop_command([Path("a.mp4")], url)
    assert loop[loop.index("-stream_loop") + 1] == "-1"
    with pytest.raises(ValueError):
        run.loop_command([Path("a.mp4"), Path("b.mp4")], url)
    multi = run.loop_command([Path("a.mp4"), Path("b.mp4")], url, Path("l.txt"))
    assert multi[multi.index("-f") + 1] == "concat"


def test_published_streams_never_carry_audio() -> None:
    url = "rtsp://m:8554/wh_dock"
    for cmd in (
        run.once_command(Path("a.mp4"), url),
        run.loop_command([Path("a.mp4")], url),
        run.loop_command([Path("a.mp4"), Path("b.mp4")], url, Path("l.txt")),
    ):
        out = cmd[cmd.index("-i") + 2 :]  # output options follow the input
        assert "-an" in out
        assert out[out.index("-map") + 1] == "0:v:0"


def test_prepare_and_synth_encoding() -> None:
    for cmd in (prepare_command(Path("in.mov"), Path("out.mp4")), synth_command(Path("s.mp4"))):
        assert "-an" in cmd
        assert cmd[cmd.index("-c:v") + 1] == "libx264"
        assert cmd[cmd.index("-g") + 1] == "15" and cmd[cmd.index("-sc_threshold") + 1] == "0"
    vf = prepare_command(Path("in.mov"), Path("out.mp4"))
    assert "fps=15" in vf[vf.index("-vf") + 1] and "640:360" in vf[vf.index("-vf") + 1]
    synth = synth_command(Path("s.mp4"))
    graph = synth[synth.index("-i") + 1]
    assert "color=c=0x404040:s=640x360:r=15:d=60" in graph and "testsrc2=s=96x96" in graph
    assert "enable='between(t,25,35)'" in graph  # ~10 s of motion per 60 s clip


class FakeProc:
    def __init__(self, polls_until_exit: int | None, code: int = 0) -> None:
        self._left = polls_until_exit
        self._code = code
        self.terminated = False

    def poll(self) -> int | None:
        if self.terminated:
            return -15
        if self._left is None:
            return None
        if self._left <= 0:
            return self._code
        self._left -= 1
        return None

    def wait(self, timeout: float | None = None) -> int:
        return self.poll() or 0

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True


def test_run_once_records_each_clip_start(tmp_path: Path) -> None:
    cmds: list[list[str]] = []
    t0 = datetime(2026, 12, 22, 23, 0, tzinfo=UTC)
    ticks = iter(range(10))

    def spawn(cmd: list[str]) -> FakeProc:
        cmds.append(cmd)
        return FakeProc(0)

    playlists = {
        "con_yard": [
            Item("a.mp4", "con_yard", Path("a.mp4")),
            Item("b.mp4", "con_yard", Path("b.mp4")),
        ]
    }
    entries = run.run_once(
        playlists,
        "rtsp://m:8554",
        threading.Event(),
        spawn=spawn,
        now=lambda: t0 + timedelta(seconds=next(ticks)),
    )
    assert [(e.clip, e.camera) for e in entries] == [("a.mp4", "con_yard"), ("b.mp4", "con_yard")]
    assert entries[1].wall_start - entries[0].wall_start == timedelta(seconds=1)
    assert [c[-1] for c in cmds] == ["rtsp://m:8554/con_yard"] * 2

    path = run.write_run_file(entries, tmp_path / "results", t0)
    assert path.name == "run-20261222T230000Z.json"
    data = json.loads(path.read_text())
    assert data[0] == {"clip": "a.mp4", "camera": "con_yard", "wall_start": t0.isoformat()}


def test_loop_publisher_restarts_crashed_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "BACKOFF_MIN_S", 0.01)
    stop = threading.Event()
    procs: list[FakeProc] = []

    def spawn(_cmd: list[str]) -> FakeProc:
        proc = FakeProc(0, code=1) if len(procs) < 2 else FakeProc(None)
        procs.append(proc)
        return proc

    pub = run.LoopPublisher("wh_dock", ["ffmpeg"], stop, spawn)
    pub.thread.start()
    for _ in range(200):
        if pub.running:
            break
        stop.wait(0.02)
    assert pub.starts == 3 and pub.running
    stop.set()
    pub.thread.join(timeout=5)
    assert procs[-1].terminated


def test_cli_run_reports_missing_synth_clips(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text("clips: []\n")
    code = cli.main(["run", "--manifest", str(manifest), "--clips-dir", str(tmp_path)])
    assert code == 2


def test_cli_defaults_from_env() -> None:
    args = cli.build_parser({"SITEWATCH_DATA_DIR": "/d"}).parse_args(["run"])
    assert args.clips_dir == Path("/d/clips") and args.results_dir == Path("/d/results")
    args = cli.build_parser({"SITEWATCH_CLIPS_DIR": "/clips"}).parse_args(["run", "--loop"])
    assert args.clips_dir == Path("/clips") and args.loop and args.rtsp == "rtsp://mediamtx:8554"


def test_run_entry_json() -> None:
    at = datetime(2026, 12, 22, tzinfo=UTC)
    assert RunEntry("a.mp4", "wh_dock", at).to_json()["wall_start"] == "2026-12-22T00:00:00+00:00"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_synth_writes_playable_clip(tmp_path: Path) -> None:
    assert cli.main(["synth", "--out", str(tmp_path), "--seconds", "2"]) == 0
    clips = sorted(p.name for p in tmp_path.iterdir())
    assert clips == sorted(f"{c}_synth.mp4" for c in DEMO_CAMERAS)
    probe = shutil.which("ffprobe")
    if probe is None:
        return
    out = subprocess.run(
        [
            probe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_name,width,height,r_frame_rate",
            "-of",
            "json",
            str(tmp_path / "wh_dock_synth.mp4"),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    streams = json.loads(out)["streams"]
    assert streams == [{"codec_name": "h264", "width": 640, "height": 360, "r_frame_rate": "15/1"}]


def test_plan_skips_cameras(tmp_path: Path) -> None:
    for camera in DEMO_CAMERAS:
        (tmp_path / f"{camera}_synth.mp4").write_bytes(b"x")
    out = plan(Manifest(clips=[]), tmp_path, skip=frozenset({"care_exit"}))
    assert "care_exit" not in out and set(out) == set(DEMO_CAMERAS) - {"care_exit"}


def test_plan_skip_everything_is_an_error(tmp_path: Path) -> None:
    for camera in DEMO_CAMERAS:
        (tmp_path / f"{camera}_synth.mp4").write_bytes(b"x")
    with pytest.raises(SimError):
        plan(Manifest(clips=[]), tmp_path, skip=frozenset(DEMO_CAMERAS))


def test_parse_skip_cameras() -> None:
    assert run.parse_skip(" care_exit, wh_dock,,") == frozenset({"care_exit", "wh_dock"})
    assert run.parse_skip("") == frozenset()
    with pytest.raises(ValueError):
        run.parse_skip("nope")


def test_cli_skip_default_comes_from_env() -> None:
    args = cli.build_parser({"SIM_SKIP_CAMERAS": "care_exit"}).parse_args(["run"])
    assert args.skip_cameras == "care_exit"
    assert cli.build_parser({}).parse_args(["run"]).skip_cameras == ""


def test_zones_edit_copies_profile(tmp_path: Path) -> None:
    src = tmp_path / "cfg"
    src.mkdir()
    (src / "demo-phone.yml").write_text("version: 0.18-0\n", encoding="utf-8")
    data = tmp_path / "data"
    target = cli.zones_edit("demo-phone", src, data)
    assert target == data / "frigate-edit" / "config.yml"
    assert target.read_text(encoding="utf-8") == "version: 0.18-0\n"
    with pytest.raises(FileNotFoundError):
        cli.zones_edit("nope", src, data)


def test_zones_edit_refuses_to_overwrite_edits_without_force(tmp_path: Path) -> None:
    src = tmp_path / "cfg"
    src.mkdir()
    (src / "demo.yml").write_text("a: 1\n", encoding="utf-8")
    data = tmp_path / "data"
    target = cli.zones_edit("demo", src, data)
    target.write_text("edited\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        cli.zones_edit("demo", src, data)
    cli.zones_edit("demo", src, data, force=True)
    assert target.read_text(encoding="utf-8") == "a: 1\n"


def test_zones_edit_needs_data_dir(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.delenv("SITEWATCH_DATA_DIR", raising=False)
    assert cli.main(["zones-edit", "--profile", "demo"]) == 2
    assert "SITEWATCH_DATA_DIR" in capsys.readouterr().err
