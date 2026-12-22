"""`sitewatch-sim`: prepare clips, synthesise placeholder clips, publish them as RTSP cameras.

    sitewatch-sim prepare <src> <dst>
    sitewatch-sim synth --out <dir> [--seconds 60]
    sitewatch-sim zones-edit --profile demo-phone
    sitewatch-sim run [--loop] [--synth] [--clip NAME] --manifest ... --rtsp rtsp://mediamtx:8554
    sitewatch-sim score --run results/run-<ts>.json --console http://127.0.0.1:8080
    sitewatch-sim soak --hours 24 --out <dir>/soak.csv [--interval 300]   (on the host)

Env defaults: SITEWATCH_CLIPS_DIR (else $SITEWATCH_DATA_DIR/clips), SITEWATCH_RESULTS_DIR
(else $SITEWATCH_DATA_DIR/results), SITEWATCH_OPERATOR_USER / SITEWATCH_OPERATOR_PASSWORD
(for `score`; run with `uv run --env-file .env sitewatch-sim score ...`),
SIM_SKIP_CAMERAS (comma-separated cameras not published, e.g. care_exit while a phone is
that camera), LOG_LEVEL.
"""

import argparse
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sitewatch.logging_utils import setup_logging
from sitewatch.sim.footage import FootageError, load_manifest
from sitewatch.sim.prepare import SYNTH_SECONDS, prepare, synth
from sitewatch.sim.run import SimError, parse_skip, plan, run_loop, run_once, write_run_file
from sitewatch.sim.score import (
    ScoreError,
    fetch_console,
    labels_for_run,
    load_run,
    score,
    write_report,
)
from sitewatch.sim.soak import DEFAULT_INTERVAL_S, SoakError, run_soak

log = logging.getLogger(__name__)

DEFAULT_MANIFEST = Path("simulator/footage/manifest.yaml")
DEFAULT_RTSP = "rtsp://mediamtx:8554"
DEFAULT_FRIGATE_CONFIG_DIR = Path("config/frigate")


def zones_edit(profile: str, config_dir: Path, data_dir: Path, *, force: bool = False) -> Path:
    """Copy config/frigate/<profile>.yml to <data>/frigate-edit/config.yml (writable copy)."""
    src = config_dir / f"{profile}.yml"
    if not src.is_file():
        raise FileNotFoundError(f"no Frigate profile {src}")
    target = data_dir / "frigate-edit" / "config.yml"
    if target.exists() and not force:
        raise FileExistsError(
            f"{target} exists (possibly with unsaved zone edits); copy the zones out, "
            "or re-run with --force to overwrite it"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, target)
    return target


def _data_subdir(env: Mapping[str, str], var: str, sub: str) -> Path:
    if env.get(var):
        return Path(env[var])
    return Path(env.get("SITEWATCH_DATA_DIR") or "data") / sub


def build_parser(env: Mapping[str, str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sitewatch-sim")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("prepare", help="convert footage to 640x360 15 fps H.264, no audio")
    p.add_argument("src", type=Path, help="a video file or a directory of videos")
    p.add_argument("dst", type=Path, help="output file, or directory")

    s = sub.add_parser("synth", help="write a <camera>_synth.mp4 test pattern per demo camera")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--seconds", type=int, default=SYNTH_SECONDS)

    r = sub.add_parser("run", help="publish clips to MediaMTX")
    r.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    r.add_argument("--rtsp", default=DEFAULT_RTSP, help="MediaMTX RTSP base URL")
    r.add_argument(
        "--clips-dir", type=Path, default=_data_subdir(env, "SITEWATCH_CLIPS_DIR", "clips")
    )
    r.add_argument(
        "--results-dir", type=Path, default=_data_subdir(env, "SITEWATCH_RESULTS_DIR", "results")
    )
    r.add_argument("--loop", action="store_true", help="repeat forever; no run file")
    r.add_argument(
        "--synth",
        action="store_true",
        help="play <camera>_synth.mp4 per demo camera (automatic when the manifest is empty)",
    )
    r.add_argument("--clip", help="play only this clip (manifest file name)")
    r.add_argument(
        "--skip-cameras",
        default=env.get("SIM_SKIP_CAMERAS", ""),
        help="comma-separated cameras not to publish (default $SIM_SKIP_CAMERAS)",
    )
    r.add_argument("--health-file", type=Path, help="touched while every publisher is running")

    c = sub.add_parser("score", help="score a run file against the labels, using the console")
    c.add_argument("--run", type=Path, required=True, help="results/run-<ts>.json from `run`")
    c.add_argument("--console", required=True, help="console base URL, e.g. http://127.0.0.1:8080")
    c.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    c.add_argument(
        "--until",
        type=datetime.fromisoformat,
        help="end of the scoring window, ISO-8601 with offset (default: now)",
    )
    c.add_argument(
        "--results-dir", type=Path, default=_data_subdir(env, "SITEWATCH_RESULTS_DIR", "results")
    )

    k = sub.add_parser("soak", help="endurance soak: sample restarts, health, outbox, memory")
    k.add_argument("--hours", type=float, required=True, help="soak length, e.g. 24 or 0.5")
    k.add_argument("--out", type=Path, required=True, help="CSV file; the summary is <out>.md")
    k.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_INTERVAL_S,
        help=f"seconds between samples (default {DEFAULT_INTERVAL_S})",
    )

    z = sub.add_parser("zones-edit", help="copy a Frigate profile to a writable file for the UI")
    z.add_argument("--profile", default="demo-phone")
    z.add_argument("--config-dir", type=Path, default=DEFAULT_FRIGATE_CONFIG_DIR)
    z.add_argument(
        "--data-dir",
        type=Path,
        default=Path(env["SITEWATCH_DATA_DIR"]) if env.get("SITEWATCH_DATA_DIR") else None,
        help="default $SITEWATCH_DATA_DIR (required: the compose override mounts it)",
    )
    z.add_argument("--force", action="store_true", help="overwrite an existing edit copy")
    return parser


def _install_stop() -> threading.Event:
    stop = threading.Event()

    def request_stop(signum: int, _frame: object) -> None:
        log.info("signal %d received; stopping", signum)
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    return stop


def _run(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    playlists = plan(
        manifest,
        args.clips_dir,
        synth=args.synth,
        only=args.clip,
        skip=parse_skip(args.skip_cameras),
    )
    stop = _install_stop()
    if args.loop:
        run_loop(playlists, args.rtsp, stop, health_file=args.health_file)
        return 0
    started = datetime.now(UTC)
    entries = run_once(playlists, args.rtsp, stop)
    path = write_run_file(entries, args.results_dir, started)
    log.info("run file written: %s", path)
    return 0


def _score(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    user, password = env.get("SITEWATCH_OPERATOR_USER"), env.get("SITEWATCH_OPERATOR_PASSWORD")
    if not user or not password:
        log.error(
            "SITEWATCH_OPERATOR_USER / SITEWATCH_OPERATOR_PASSWORD are not set; run with "
            "`uv run --env-file .env sitewatch-sim score ...`"
        )
        return 2
    run = load_run(args.run)
    labels = labels_for_run(run, args.manifest)
    now = args.until if args.until is not None else datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("--until must include a UTC offset, e.g. 2026-12-22T06:00:00Z")
    since = min(e.wall_start for e in run) - timedelta(seconds=5)
    incidents, noise = fetch_console(args.console, user, password, since, now)
    report = score(run, labels, incidents, noise, now=now)
    json_path, md_path = write_report(report, args.results_dir)
    print(report.sample_statement)
    print(json_path)
    print(md_path)
    return 0


def main(argv: list[str] | None = None) -> int:
    env = os.environ
    setup_logging(env.get("LOG_LEVEL", "INFO"))
    args = build_parser(env).parse_args(argv)
    try:
        if args.command == "prepare":
            for out in prepare(args.src, args.dst):
                print(out)
            return 0
        if args.command == "synth":
            for out in synth(args.out, args.seconds):
                print(out)
            return 0
        if args.command == "zones-edit":
            if args.data_dir is None:
                log.error(
                    "SITEWATCH_DATA_DIR is not set and --data-dir not given; run with "
                    "`uv run --env-file .env sitewatch-sim zones-edit ...`"
                )
                return 2
            print(zones_edit(args.profile, args.config_dir, args.data_dir, force=args.force))
            return 0
        if args.command == "score":
            return _score(args, env)
        if args.command == "soak":
            summary = run_soak(args.hours, args.out, interval_s=args.interval)
            print(f"soak verdict: {summary.verdict}")
            print(args.out.with_suffix(".md"))
            return 0 if summary.verdict != "FAIL" else 1
        return _run(args)
    except (
        FootageError,
        SimError,
        ScoreError,
        SoakError,
        FileNotFoundError,
        FileExistsError,
        ValueError,
    ) as exc:
        log.error("%s", exc)
        return 2
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode(errors="replace")[-2000:] if exc.stderr else ""
        log.error("ffmpeg failed (exit %s): %s", exc.returncode, stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
