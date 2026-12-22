"""Publish clips to MediaMTX as fake RTSP cameras (`ffmpeg -re ... -c copy -f rtsp`).

One publisher per camera, all cameras in parallel. With `loop`, each camera's clips repeat
forever and a crashed ffmpeg (e.g. MediaMTX restarting) is restarted with backoff. Without
`loop`, each clip plays once and a run file `run-<ts>.json` records when each clip started
(wall clock, UTC), which Task 13 scores against the label files.

When the manifest has no clips (or `synth=True`), each demo camera plays the placeholder
`<camera>_synth.mp4` from the clips dir (made by `sitewatch-sim synth`).
"""

import json
import logging
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Protocol

from sitewatch.sim.footage import DEMO_CAMERAS, Manifest, RunEntry
from sitewatch.sim.prepare import synth_name

log = logging.getLogger(__name__)

BACKOFF_MIN_S: Final = 2.0
BACKOFF_MAX_S: Final = 30.0
STABLE_RUN_S: Final = 30.0
HEALTH_INTERVAL_S: Final = 5.0


class SimError(RuntimeError):
    """Nothing to play, or a clip file is missing."""


class Process(Protocol):
    def poll(self) -> int | None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


Spawner = Callable[[list[str]], Process]


def default_spawn(cmd: list[str]) -> Process:
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL)


@dataclass(frozen=True)
class Item:
    """One clip to publish: `name` is the clip's manifest file name (or synth name)."""

    name: str
    camera: str
    path: Path


def parse_skip(value: str) -> frozenset[str]:
    """Comma-separated camera names (SIM_SKIP_CAMERAS) -> set; unknown names are an error."""
    names = frozenset(n.strip() for n in value.split(",") if n.strip())
    unknown = names - DEMO_CAMERAS
    if unknown:
        raise ValueError(
            f"unknown camera(s) in SIM_SKIP_CAMERAS: {', '.join(sorted(unknown))}; "
            f"known: {', '.join(sorted(DEMO_CAMERAS))}"
        )
    return names


def plan(
    manifest: Manifest,
    clips_dir: Path,
    *,
    synth: bool = False,
    only: str | None = None,
    skip: frozenset[str] = frozenset(),
) -> dict[str, list[Item]]:
    """camera -> its clips in manifest order. Raises SimError if anything is missing."""
    items: list[Item] = []
    if synth or not manifest.clips:
        for camera in sorted(DEMO_CAMERAS):
            name = synth_name(camera)
            path = clips_dir / name
            if path.is_file():
                items.append(Item(name, camera, path))
            else:
                log.warning("no %s in %s; camera %s stays dark", name, clips_dir, camera)
        if not items:
            raise SimError(
                f"manifest has no clips and no *_synth.mp4 in {clips_dir}; "
                "run `sitewatch-sim synth --out <clips dir>` first"
            )
    else:
        missing: list[str] = []
        for clip in manifest.clips:
            path = clips_dir / clip.file
            if not path.is_file():
                missing.append(clip.file)
            items.append(Item(clip.file, clip.camera, path))
        if missing:
            raise SimError(f"clips missing from {clips_dir}: {', '.join(missing)}")
    if skip:
        items = [i for i in items if i.camera not in skip]
        if not items:
            raise SimError(f"every camera is skipped ({', '.join(sorted(skip))}); nothing to play")
    if only is not None:
        items = [i for i in items if i.name == only]
        if not items:
            raise SimError(f"clip {only!r} is not in the plan")
    by_camera: dict[str, list[Item]] = {}
    for item in items:
        by_camera.setdefault(item.camera, []).append(item)
    return by_camera


def camera_url(rtsp: str, camera: str) -> str:
    return f"{rtsp.rstrip('/')}/{camera}"


def _output(url: str) -> list[str]:
    # First video stream only, never audio (global constraint), even for an unprepared clip.
    return ["-map", "0:v:0", "-an", "-c", "copy", "-f", "rtsp", "-rtsp_transport", "tcp", url]


def _base(ffmpeg: str) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning", "-re"]


def once_command(path: Path, url: str, ffmpeg: str = "ffmpeg") -> list[str]:
    return [*_base(ffmpeg), "-i", str(path), *_output(url)]


def loop_command(
    paths: list[Path], url: str, concat_list: Path | None = None, ffmpeg: str = "ffmpeg"
) -> list[str]:
    """Loop one file, or a concat playlist of several (all prepared with the same encoding)."""
    if len(paths) == 1:
        return [*_base(ffmpeg), "-stream_loop", "-1", "-i", str(paths[0]), *_output(url)]
    if concat_list is None:
        raise ValueError("several clips need a concat list file")
    return [
        *_base(ffmpeg),
        "-stream_loop",
        "-1",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list),
        *_output(url),
    ]


def write_concat_list(paths: list[Path], target: Path) -> Path:
    lines = [f"file '{p.resolve().as_posix()}'" for p in paths]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _stop_process(proc: Process) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


class LoopPublisher:
    """Keeps one ffmpeg publishing a camera's playlist; restarts it with backoff."""

    def __init__(
        self,
        camera: str,
        cmd: list[str],
        stop: threading.Event,
        spawn: Spawner = default_spawn,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.camera = camera
        self._cmd = cmd
        self._stop = stop
        self._spawn = spawn
        self._monotonic = monotonic
        self._proc: Process | None = None
        self.starts = 0
        self.thread = threading.Thread(target=self.run, name=f"publish-{camera}", daemon=True)

    @property
    def running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def run(self) -> None:
        backoff = BACKOFF_MIN_S
        while not self._stop.is_set():
            started = self._monotonic()
            try:
                self._proc = self._spawn(self._cmd)
            except OSError as exc:
                log.error("%s: cannot start ffmpeg: %s", self.camera, exc)
                self._proc = None
            else:
                self.starts += 1
                log.info("%s: publishing", self.camera)
                proc = self._proc
                while proc.poll() is None and not self._stop.wait(0.5):
                    pass
                if self._stop.is_set():
                    _stop_process(proc)
                    return
                log.warning("%s: ffmpeg exited with %s", self.camera, proc.poll())
            if self._monotonic() - started >= STABLE_RUN_S:
                backoff = BACKOFF_MIN_S
            if self._stop.wait(backoff):
                return
            backoff = min(backoff * 2, BACKOFF_MAX_S)


def run_loop(
    playlists: Mapping[str, list[Item]],
    rtsp: str,
    stop: threading.Event,
    *,
    health_file: Path | None = None,
    spawn: Spawner = default_spawn,
    ffmpeg: str = "ffmpeg",
) -> None:
    """Publish every camera's playlist forever (until `stop`)."""
    with tempfile.TemporaryDirectory(prefix="sitewatch-sim-") as tmp:
        publishers: list[LoopPublisher] = []
        for camera, items in sorted(playlists.items()):
            paths = [i.path for i in items]
            concat = (
                write_concat_list(paths, Path(tmp) / f"{camera}.txt") if len(paths) > 1 else None
            )
            cmd = loop_command(paths, camera_url(rtsp, camera), concat, ffmpeg)
            log.info("%s: looping %s", camera, ", ".join(i.name for i in items))
            publishers.append(LoopPublisher(camera, cmd, stop, spawn))
        for p in publishers:
            p.thread.start()
        while not stop.wait(HEALTH_INTERVAL_S):
            if health_file is not None and all(p.running for p in publishers):
                health_file.touch()
        for p in publishers:
            p.thread.join(timeout=10)


def run_once(
    playlists: Mapping[str, list[Item]],
    rtsp: str,
    stop: threading.Event,
    *,
    spawn: Spawner = default_spawn,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ffmpeg: str = "ffmpeg",
) -> list[RunEntry]:
    """Play each camera's clips once, cameras in parallel. Returns entries by wall_start."""
    entries: list[RunEntry] = []
    lock = threading.Lock()

    def play(camera: str, items: list[Item]) -> None:
        url = camera_url(rtsp, camera)
        for item in items:
            if stop.is_set():
                return
            with lock:
                entries.append(RunEntry(clip=item.name, camera=camera, wall_start=now()))
            proc = spawn(once_command(item.path, url, ffmpeg))
            while proc.poll() is None and not stop.wait(0.2):
                pass
            if stop.is_set():
                _stop_process(proc)
                return
            code = proc.poll()
            if code != 0:
                log.warning("%s: ffmpeg exited with %s while playing %s", camera, code, item.name)

    threads = [
        threading.Thread(target=play, args=(camera, items), name=f"play-{camera}")
        for camera, items in sorted(playlists.items())
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(entries, key=lambda e: e.wall_start)


def write_run_file(entries: list[RunEntry], results_dir: Path, at: datetime) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    target = results_dir / f"run-{at.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    target.write_text(json.dumps([e.to_json() for e in entries], indent=2) + "\n", "utf-8")
    return target
