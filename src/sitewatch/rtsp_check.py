"""`sitewatch check-rtsp`: probe an RTSP URL (from an env var) with ffprobe and summarise it.

The URL never appears in argv of this process; ffprobe's own argv has it for a moment (an
ffprobe limitation), but everything we print goes through `redact_url`.
"""

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, cast
from urllib.parse import unquote

from sitewatch.logging_utils import redact_url

TIMEOUT_S: Final = 10.0

HINTS: Final = (
    "Are the laptop and the phone on the same Wi-Fi (not a guest network)?",
    "Is the RTSP app open in the foreground and streaming?",
    "Is the phone's auto-lock off (the app stops when the screen locks)?",
    "Are the username, password, port and path right? (URL-encode special characters.)",
)

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class StreamInfo:
    codec: str
    width: int
    height: int
    fps: float
    has_audio: bool


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    info: StreamInfo | None = None
    error: str = ""


def default_runner(args: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        args, capture_output=True, text=True, errors="replace", check=False, **kwargs
    )


def _secrets(url: str) -> list[str]:
    """Literal strings to scrub from any output: the URL, its userinfo and password."""
    rest = url.split("://", 1)[-1]
    userinfo = rest.rpartition("@")[0] if "@" in rest else ""
    found = {url}
    if userinfo:
        found.update({userinfo, unquote(userinfo)})
        for part in (userinfo.partition(":")[2],):
            found.update({part, unquote(part)})
    return sorted((x for x in found if x), key=len, reverse=True)


def scrub(text: str, url: str) -> str:
    """Remove the known secrets, then any remaining URL credentials, from `text`."""
    for secret in _secrets(url):
        text = text.replace(secret, "***")
    return redact_url(text)


def display_url(url: str) -> str:
    """rtsp://***@host:port/<first path segment>/... (later path tokens can be secrets)."""
    scheme, sep, rest = url.partition("://")
    if not sep:
        return "***"
    hostpath = rest.rpartition("@")[2]
    host, slash, path = hostpath.partition("/")
    shown = f"{scheme}://***@{host}"
    if not slash:
        return shown
    first, more = path.split("/", 1)[0], "/" in path
    first = first.split("?", 1)[0].split("#", 1)[0]
    return f"{shown}/{first}" + ("/..." if more or first != path else "")


def _rate(value: str | None) -> float:
    if not value or "/" not in value:
        return 0.0
    num, _, den = value.partition("/")
    try:
        return float(num) / float(den) if float(den) else 0.0
    except ValueError:
        return 0.0


def parse_probe(raw: str) -> StreamInfo:
    """Parse `ffprobe -show_streams -of json`. Raises ValueError when there is no video."""
    doc = cast("dict[str, Any]", json.loads(raw))
    streams = cast("list[dict[str, Any]]", doc.get("streams") or [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError("no video stream found")
    fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
    return StreamInfo(
        codec=str(video.get("codec_name", "?")),
        width=int(video.get("width", 0)),
        height=int(video.get("height", 0)),
        fps=fps,
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
    )


def run_check(url: str, runner: Runner | None = None) -> CheckResult:
    run = runner or default_runner
    args = [
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-show_streams",
        "-of",
        "json",
        url,
    ]
    try:
        proc = run(args, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return CheckResult(False, error=f"timed out after {TIMEOUT_S:.0f} s")
    except FileNotFoundError:
        return CheckResult(False, error="ffprobe not found on PATH (install ffmpeg)")
    if proc.returncode != 0:
        detail = scrub(proc.stderr or "", url).strip()[-600:]
        return CheckResult(False, error=detail or f"ffprobe exited with {proc.returncode}")
    try:
        return CheckResult(True, info=parse_probe(proc.stdout))
    except (ValueError, TypeError):
        return CheckResult(False, error="connected, but no readable video stream")


def format_result(url: str, result: CheckResult) -> str:
    lines = [f"url: {display_url(url)}"]
    if result.ok and result.info is not None:
        i = result.info
        lines += [
            "reachable: yes",
            f"video: {i.codec} {i.width}x{i.height} @ {i.fps:.2f} fps",
        ]
        if i.has_audio:
            lines.append("audio: yes (recordings strip audio; stripped by Frigate)")
        else:
            lines.append("audio: no")
        if i.width * i.height > 1280 * 720:
            lines.append("note: above 720p; lower the app's resolution if the CPU is high")
        return "\n".join(lines)
    lines.append("reachable: no")
    lines.append(f"error: {scrub(result.error, url)}")
    lines.append("check:")
    lines += [f"  - {h}" for h in HINTS]
    return "\n".join(lines)
