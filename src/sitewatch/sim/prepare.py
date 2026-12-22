"""Clip preparation with ffmpeg: real footage (`prepare`) and placeholder clips (`synth`).

Every output is H.264 (yuv420p), 640x360, 15 fps, a keyframe every second, no audio, so
`sitewatch-sim run` can publish it with `-c copy` and Frigate can start decoding within 1 s.
"""

import logging
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from sitewatch.sim.footage import DEMO_CAMERAS

log = logging.getLogger(__name__)

WIDTH: Final = 640
HEIGHT: Final = 360
FPS: Final = 15
SYNTH_SECONDS: Final = 60
MOTION_SECONDS: Final = 10  # per synth clip, i.e. ~10 s of motion per minute when looped
VIDEO_SUFFIXES: Final = frozenset({".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm"})

# Keyframe every FPS frames (1 s), no scene-cut keyframes, so segments are regular.
_ENCODE: Final = (
    "-an",
    "-c:v",
    "libx264",
    "-preset",
    "veryfast",
    "-profile:v",
    "main",
    "-pix_fmt",
    "yuv420p",
    "-g",
    str(FPS),
    "-keyint_min",
    str(FPS),
    "-sc_threshold",
    "0",
    "-movflags",
    "+faststart",
)


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise FileNotFoundError("ffmpeg not found on PATH")
    return exe


def prepare_command(src: Path, dst: Path, ffmpeg: str = "ffmpeg") -> list[str]:
    """Scale/letterbox to 640x360, resample to 15 fps, strip audio."""
    vf = (
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}"
    )
    return [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(src), "-vf", vf, *_ENCODE, str(dst)]


def synth_command(dst: Path, seconds: int = SYNTH_SECONDS, ffmpeg: str = "ffmpeg") -> list[str]:
    """A static grey 640x360 frame; for MOTION_SECONDS of every clip a 96x96 test-pattern tile
    (lavfi testsrc2) slides across it. Same encoding as prepared clips.

    The motion is local and intermittent on purpose: a full-frame test pattern changes almost
    every pixel, which Frigate discards as a lightning/IR switch (the detector never runs), and
    constant motion would saturate the CPU detector and record every second to disk.
    """
    tile = 96
    start = max(0, (seconds - MOTION_SECONDS) // 2)
    end = min(seconds, start + MOTION_SECONDS)
    speed = (WIDTH - tile) / max(1, end - start)
    graph = (
        f"color=c=0x404040:s={WIDTH}x{HEIGHT}:r={FPS}:d={seconds}[bg];"
        f"testsrc2=s={tile}x{tile}:r={FPS}:d={seconds}[fg];"
        f"[bg][fg]overlay=x='(t-{start})*{speed:.3f}':y={(HEIGHT - tile) // 2}"
        f":enable='between(t,{start},{end})':shortest=1"
    )
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        graph,
        *_ENCODE,
        str(dst),
    ]


def synth_name(camera: str) -> str:
    return f"{camera}_synth.mp4"


def _run(cmd: list[str]) -> None:
    log.info("running %s", " ".join(cmd[:1] + cmd[-1:]))
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, capture_output=True)


def _sources(src: Path) -> Iterable[Path]:
    if src.is_dir():
        return sorted(p for p in src.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES)
    return [src]


def prepare(src: Path, dst: Path) -> list[Path]:
    """Prepare one file (dst = file or dir) or every video in a dir (dst = dir)."""
    exe = _ffmpeg()
    if not src.exists():
        raise FileNotFoundError(f"{src} does not exist")
    many = src.is_dir()
    if many or dst.is_dir():
        dst.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for source in _sources(src):
        target = dst / f"{source.stem}.mp4" if (many or dst.is_dir()) else dst
        if target.resolve() == source.resolve():
            raise ValueError(f"refusing to overwrite the source {source}")
        _run(prepare_command(source, target, exe))
        out.append(target)
    return out


def synth(out_dir: Path, seconds: int = SYNTH_SECONDS) -> list[Path]:
    """Write `<camera>_synth.mp4` for every demo camera into out_dir."""
    exe = _ffmpeg()
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for camera in sorted(DEMO_CAMERAS):
        target = out_dir / synth_name(camera)
        _run(synth_command(target, seconds, exe))
        written.append(target)
    return written
