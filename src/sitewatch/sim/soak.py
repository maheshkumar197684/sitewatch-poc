"""Endurance soak sampler: `sitewatch-sim soak --hours N --out <file.csv>`.

Every `interval_s` (default 5 min) it records, for every container of the compose project:
state, health, Docker restart count and memory (`docker stats --no-stream`), plus the site
agent's outbox backlog (`pending_count`, read-only from its SQLite DB inside the container).
Rows are appended to a CSV as they are taken, and a markdown summary next to it is rewritten
after every sample, so a soak that is interrupted still leaves usable results.

Verdict:
- FAIL if any container restarted or was recreated, any container is not running/healthy at
  the end, or the outbox has not drained (pending > 0 at every one of the final checks).
- WARN if memory of a watched service grew by more than max(50 MiB, 50 %) from start to end.
- PASS otherwise.

Docker access goes through an injectable runner, so the logic is unit-tested with fakes.
Nothing secret is read or printed: only container metadata, counts and memory.
"""

import csv
import json
import logging
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

log = logging.getLogger(__name__)

PROJECT: Final = "sitewatch"
AGENT_SERVICE: Final = "site-agent"
WATCHED_MEMORY: Final = ("console", "site-agent", "frigate")
DEFAULT_INTERVAL_S: Final = 300
FINAL_DRAIN_CHECKS: Final = 6
FINAL_DRAIN_SPACING_S: Final = 5.0
MEM_GROWTH_MIN_MIB: Final = 50.0
MEM_GROWTH_RATIO: Final = 0.5

CSV_FIELDS: Final[tuple[str, ...]] = (
    "timestamp",
    "service",
    "container_id",
    "state",
    "health",
    "restarts",
    "mem_mib",
    "outbox_pending",
    "outbox_dead_letter",
)

_PENDING_SCRIPT: Final = (
    "import sqlite3;"
    "c=sqlite3.connect('file:/data/outbox/outbox.db?mode=ro',uri=True,timeout=10);"
    "print(c.execute('SELECT COUNT(*) FROM outbox').fetchone()[0],"
    "c.execute('SELECT COUNT(*) FROM dead_letter').fetchone()[0])"
)

_UNITS: Final = {
    "b": 1 / 2**20,
    "kib": 1 / 1024,
    "kb": 1000 / 2**20,
    "mib": 1.0,
    "mb": 1e6 / 2**20,
    "gib": 1024.0,
    "gb": 1e9 / 2**20,
}
_MEM_RE: Final = re.compile(r"^\s*([0-9.]+)\s*([a-zA-Z]+)")

Runner = Callable[[Sequence[str]], str]


class SoakError(Exception):
    """Docker could not be queried at all (not a per-sample problem)."""


def docker_runner(args: Sequence[str]) -> str:
    """Run a docker command and return stdout. Raises SoakError on failure."""
    try:
        done = subprocess.run(list(args), capture_output=True, text=True, timeout=120, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SoakError(f"{' '.join(args[:3])} failed: {type(exc).__name__}") from exc
    return done.stdout


@dataclass(frozen=True)
class ContainerSample:
    service: str
    container_id: str
    state: str
    health: str  # healthy | unhealthy | starting | none
    restarts: int
    mem_mib: float | None


@dataclass(frozen=True)
class Sample:
    at: datetime
    containers: dict[str, ContainerSample]  # by service
    outbox_pending: int | None
    outbox_dead_letter: int | None


def parse_mem_mib(text: str) -> float | None:
    """'123.4MiB / 7.6GiB' -> 123.4 (the usage part, in MiB)."""
    match = _MEM_RE.match(text)
    if match is None:
        return None
    factor = _UNITS.get(match.group(2).lower())
    if factor is None:
        return None
    return float(match.group(1)) * factor


def _inspect(runner: Runner) -> list[dict[str, Any]]:
    ids = runner(
        [
            "docker",
            "ps",
            "-a",
            "-q",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={PROJECT}",
        ]
    ).split()
    if not ids:
        return []
    data: object = json.loads(runner(["docker", "inspect", *ids]) or "[]")
    if not isinstance(data, list):
        return []
    return [cast(dict[str, Any], d) for d in cast(list[Any], data) if isinstance(d, dict)]


def _memory(runner: Runner) -> dict[str, float]:
    out = runner(["docker", "stats", "--no-stream", "--format", "{{.ID}}\t{{.MemUsage}}"])
    mem: dict[str, float] = {}
    for line in out.splitlines():
        if "\t" not in line:
            continue
        cid, usage = line.split("\t", 1)
        value = parse_mem_mib(usage)
        if value is not None:
            mem[cid.strip()] = value
    return mem


def containers(runner: Runner) -> dict[str, ContainerSample]:
    """The project's long-running containers by service (one-off `run` containers skipped)."""
    mem = _memory(runner)
    found: dict[str, ContainerSample] = {}
    for item in _inspect(runner):
        config = cast(dict[str, Any], item.get("Config") or {})
        labels = cast(dict[str, str], config.get("Labels") or {})
        if labels.get("com.docker.compose.oneoff", "False") == "True":
            continue
        service = labels.get("com.docker.compose.service", "")
        if not service:
            continue
        state = cast(dict[str, Any], item.get("State") or {})
        health = cast(dict[str, Any], state.get("Health") or {})
        cid = str(item.get("Id", ""))
        mem_mib = next((v for k, v in mem.items() if k and cid.startswith(k)), None)
        found[service] = ContainerSample(
            service=service,
            container_id=cid[:12],
            state=str(state.get("Status", "unknown")),
            health=str(health.get("Status", "none")),
            restarts=int(item.get("RestartCount", 0) or 0),
            mem_mib=mem_mib,
        )
    return found


def outbox_counts(runner: Runner, agent: ContainerSample | None) -> tuple[int | None, int | None]:
    """(pending, dead_letter) from the agent's outbox, or (None, None) if unreadable."""
    if agent is None or agent.state != "running":
        return None, None
    try:
        out = runner(["docker", "exec", agent.container_id, "python", "-c", _PENDING_SCRIPT])
        pending, dead = out.split()
        return int(pending), int(dead)
    except (SoakError, ValueError):
        log.warning("could not read the outbox counts")
        return None, None


def take_sample(runner: Runner, now: datetime) -> Sample:
    found = containers(runner)
    pending, dead = outbox_counts(runner, found.get(AGENT_SERVICE))
    return Sample(now, found, pending, dead)


def _opt(value: int | None) -> str:
    return "" if value is None else str(value)


def csv_rows(sample: Sample) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for c in sorted(sample.containers.values(), key=lambda c: c.service):
        rows.append(
            {
                "timestamp": sample.at.isoformat(timespec="seconds"),
                "service": c.service,
                "container_id": c.container_id,
                "state": c.state,
                "health": c.health,
                "restarts": str(c.restarts),
                "mem_mib": "" if c.mem_mib is None else f"{c.mem_mib:.1f}",
                "outbox_pending": _opt(sample.outbox_pending),
                "outbox_dead_letter": _opt(sample.outbox_dead_letter),
            }
        )
    return rows


@dataclass
class ServiceSummary:
    service: str
    restarts_delta: int = 0
    recreated: bool = False
    missing_samples: int = 0
    unhealthy_samples: int = 0
    end_state: str = "missing"
    end_health: str = "none"
    mem_start: float | None = None
    mem_end: float | None = None
    mem_max: float | None = None

    @property
    def mem_growth_flag(self) -> bool:
        if self.mem_start is None or self.mem_end is None:
            return False
        growth = self.mem_end - self.mem_start
        return growth > max(MEM_GROWTH_MIN_MIB, MEM_GROWTH_RATIO * self.mem_start)


@dataclass
class SoakSummary:
    started: datetime
    ended: datetime
    samples: int
    services: dict[str, ServiceSummary]
    max_pending: int | None
    final_pending: int | None
    final_dead_letter: int | None
    dead_letter_delta: int | None
    problems: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])

    @property
    def verdict(self) -> str:
        if self.problems:
            return "FAIL"
        if self.warnings:
            return "WARN"
        return "PASS"


def summarise(
    samples: Sequence[Sample], final_pending: int | None = None, *, final: bool = False
) -> SoakSummary:
    """Summarise the samples. `final_pending` is the drained-outbox check at the end (the lowest
    of a few readings). Interim summaries (`final=False`) fall back to the last sample's
    reading; the final summary never does: an unreadable final check (None) is a FAIL."""
    if not samples:
        raise ValueError("no samples")
    first, last = samples[0], samples[-1]
    services: dict[str, ServiceSummary] = {}
    for name in sorted({s for sample in samples for s in sample.containers}):
        summ = ServiceSummary(name)
        seen = [sample.containers.get(name) for sample in samples]
        present = [c for c in seen if c is not None]
        summ.missing_samples = len(seen) - len(present)
        summ.unhealthy_samples = sum(1 for c in present if c.health == "unhealthy")
        if present:
            summ.restarts_delta = present[-1].restarts - present[0].restarts
            summ.recreated = len({c.container_id for c in present}) > 1
        end = last.containers.get(name)
        if end is not None:
            summ.end_state, summ.end_health = end.state, end.health
        mems = [c.mem_mib for c in present if c.mem_mib is not None]
        if mems:
            summ.mem_start, summ.mem_end, summ.mem_max = mems[0], mems[-1], max(mems)
        services[name] = summ

    pendings = [s.outbox_pending for s in samples if s.outbox_pending is not None]
    final_value = final_pending if final or final_pending is not None else last.outbox_pending
    dead = [s.outbox_dead_letter for s in samples if s.outbox_dead_letter is not None]
    out = SoakSummary(
        started=first.at,
        ended=last.at,
        samples=len(samples),
        services=services,
        max_pending=max(pendings) if pendings else None,
        final_pending=final_value,
        final_dead_letter=dead[-1] if dead else None,
        dead_letter_delta=dead[-1] - dead[0] if dead else None,
    )
    for summ in services.values():
        if summ.restarts_delta > 0:
            out.problems.append(f"{summ.service} restarted {summ.restarts_delta} time(s)")
        if summ.recreated:
            out.problems.append(f"{summ.service} container was recreated")
        if summ.end_state != "running":
            out.problems.append(f"{summ.service} is {summ.end_state} at the end")
        elif summ.end_health == "unhealthy":
            out.problems.append(f"{summ.service} is unhealthy at the end")
        if summ.unhealthy_samples:
            out.warnings.append(f"{summ.service} unhealthy in {summ.unhealthy_samples} sample(s)")
        if summ.missing_samples:
            out.warnings.append(f"{summ.service} missing in {summ.missing_samples} sample(s)")
        if summ.service in WATCHED_MEMORY and summ.mem_growth_flag:
            out.warnings.append(
                f"{summ.service} memory grew {summ.mem_start:.0f} -> {summ.mem_end:.0f} MiB"
            )
    if final_value is None:
        out.problems.append(
            "final outbox state could not be read"
            if final
            else "outbox pending_count could not be read at the end"
        )
    elif final_value > 0:
        out.problems.append(f"outbox not drained: pending_count {final_value} at the end")
    if out.dead_letter_delta:
        out.warnings.append(f"{out.dead_letter_delta} item(s) dead-lettered during the soak")
    return out


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}"


def render_markdown(summary: SoakSummary, csv_path: Path | None = None) -> str:
    hours = (summary.ended - summary.started).total_seconds() / 3600
    lines = [
        f"# Soak summary: {summary.verdict}",
        "",
        f"- Window: {summary.started.isoformat(timespec='seconds')} -> "
        f"{summary.ended.isoformat(timespec='seconds')} ({hours:.2f} h, "
        f"{summary.samples} samples)",
        f"- Outbox pending_count: max {_fmt(summary.max_pending)}, "
        f"at the end {_fmt(summary.final_pending)}; dead letters at the end "
        f"{_fmt(summary.final_dead_letter)} (+{_fmt(summary.dead_letter_delta)} during the soak)",
    ]
    if csv_path is not None:
        lines.append(f"- Samples: `{csv_path.name}`")
    lines += [
        "",
        "| service | restarts (delta) | recreated | end state | end health | unhealthy samples "
        "| mem start MiB | mem end MiB | mem max MiB |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summary.services.values():
        lines.append(
            f"| {s.service} | {s.restarts_delta} | {'yes' if s.recreated else 'no'} "
            f"| {s.end_state} | {s.end_health} | {s.unhealthy_samples} | {_fmt(s.mem_start)} "
            f"| {_fmt(s.mem_end)} | {_fmt(s.mem_max)} |"
        )
    lines += ["", "## Problems (FAIL)", ""]
    lines += [f"- {p}" for p in summary.problems] or ["- none"]
    lines += ["", "## Warnings", ""]
    lines += [f"- {w}" for w in summary.warnings] or ["- none"]
    return "\n".join(lines) + "\n"


def final_drain_check(
    runner: Runner,
    sleep: Callable[[float], None],
    checks: int = FINAL_DRAIN_CHECKS,
    spacing_s: float = FINAL_DRAIN_SPACING_S,
) -> int | None:
    """Lowest outbox pending_count over a few readings (heartbeats are always in flight).
    None when no reading succeeded; a failing docker call counts as an unreadable reading and
    never aborts the soak (the final summary must still be written)."""
    readings: list[int] = []
    for i in range(checks):
        try:
            found = containers(runner)
            pending, _dead = outbox_counts(runner, found.get(AGENT_SERVICE))
        except SoakError as exc:
            log.warning("final outbox reading failed: %s", exc)
            pending = None
        if pending is not None:
            readings.append(pending)
            if pending == 0:
                break
        if i < checks - 1:
            sleep(spacing_s)
    return min(readings) if readings else None


def run_soak(
    hours: float,
    out: Path,
    *,
    interval_s: float = DEFAULT_INTERVAL_S,
    runner: Runner = docker_runner,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    stop: Callable[[], bool] = lambda: False,
) -> SoakSummary:
    """Sample until `hours` have passed (a sample at the start and one at the end), writing
    the CSV as it goes and the markdown summary (`<out>.md` stem) after every sample."""
    if hours <= 0 or interval_s <= 0:
        raise ValueError("--hours and --interval must be positive")
    out.parent.mkdir(parents=True, exist_ok=True)
    md_path = out.with_suffix(".md")
    samples: list[Sample] = []
    deadline = monotonic() + hours * 3600
    summary: SoakSummary | None = None
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer: csv.DictWriter[str] = csv.DictWriter(fh, fieldnames=list(CSV_FIELDS))
        writer.writeheader()
        while True:
            try:
                sample = take_sample(runner, now())
            except SoakError as exc:
                log.warning("sample skipped: %s", exc)
            else:
                samples.append(sample)
                writer.writerows(csv_rows(sample))
                fh.flush()
                summary = summarise(samples)
                md_path.write_text(render_markdown(summary, out), encoding="utf-8")
                log.info(
                    "sample %d: %d containers, outbox pending %s, verdict so far %s",
                    len(samples),
                    len(sample.containers),
                    sample.outbox_pending,
                    summary.verdict,
                )
            remaining = deadline - monotonic()
            if remaining <= 0 or stop():
                break
            sleep(min(interval_s, remaining))
    if not samples:
        raise SoakError("no sample could be taken (is Docker running?)")
    try:
        final_pending = final_drain_check(runner, sleep)
    except SoakError as exc:  # defensive: recorded as unreadable, never aborts the summary
        log.warning("final outbox check failed: %s", exc)
        final_pending = None
    summary = summarise(samples, final_pending=final_pending, final=True)
    md_path.write_text(render_markdown(summary, out), encoding="utf-8")
    return summary
