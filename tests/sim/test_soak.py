import csv
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sitewatch.sim.cli import main
from sitewatch.sim.soak import (
    ContainerSample,
    Sample,
    SoakError,
    containers,
    final_drain_check,
    outbox_counts,
    parse_mem_mib,
    render_markdown,
    run_soak,
    summarise,
)

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


class FakeDocker:
    """Answers the docker commands the sampler runs from mutable state."""

    def __init__(self) -> None:
        self.services: dict[str, dict[str, Any]] = {
            "console": {"id": "a" * 64, "status": "running", "health": "healthy", "restarts": 0},
            "site-agent": {"id": "b" * 64, "status": "running", "health": "healthy", "restarts": 0},
            "frigate": {"id": "c" * 64, "status": "running", "health": "healthy", "restarts": 0},
            "sim": {"id": "d" * 64, "status": "running", "health": None, "restarts": 0},
        }
        self.mem = {
            "console": "80MiB / 7.6GiB",
            "site-agent": "60MiB / 7.6GiB",
            "frigate": "1.2GiB / 7.6GiB",
        }
        self.pending: list[int] = [0]
        self.dead = 0
        self.calls: list[list[str]] = []
        self.fail_ps = False

    def __call__(self, args: Sequence[str]) -> str:
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["docker", "ps"]:
            if self.fail_ps:
                raise SoakError("docker ps failed")
            return "\n".join(s["id"] for s in self.services.values()) + "\n"
        if args[:2] == ["docker", "inspect"]:
            items: list[dict[str, Any]] = []
            for name, s in self.services.items():
                if s["id"] not in args:
                    continue
                state: dict[str, Any] = {"Status": s["status"]}
                if s["health"]:
                    state["Health"] = {"Status": s["health"]}
                items.append(
                    {
                        "Id": s["id"],
                        "RestartCount": s["restarts"],
                        "State": state,
                        "Config": {"Labels": {"com.docker.compose.service": name}},
                    }
                )
            items.append(  # a one-off `docker compose run` container: ignored
                {
                    "Id": "e" * 64,
                    "RestartCount": 0,
                    "State": {"Status": "running"},
                    "Config": {
                        "Labels": {
                            "com.docker.compose.service": "sim",
                            "com.docker.compose.oneoff": "True",
                        }
                    },
                }
            )
            return json.dumps(items)
        if args[:2] == ["docker", "stats"]:
            return (
                "\n".join(f"{self.services[n]['id'][:12]}\t{m}" for n, m in self.mem.items()) + "\n"
            )
        if args[:2] == ["docker", "exec"]:
            assert args[2] == self.services["site-agent"]["id"][:12]
            value = self.pending.pop(0) if len(self.pending) > 1 else self.pending[0]
            return f"{value} {self.dead}\n"
        raise AssertionError(f"unexpected command {args}")


def test_parse_mem_mib() -> None:
    assert parse_mem_mib("123.4MiB / 7.6GiB") == pytest.approx(123.4)
    assert parse_mem_mib("1.5GiB / 7.6GiB") == pytest.approx(1536)
    assert parse_mem_mib("512KiB / 1GiB") == pytest.approx(0.5)
    assert parse_mem_mib("0B / 0B") == 0
    assert parse_mem_mib("--") is None


def test_containers_reads_state_health_restarts_memory_and_skips_oneoff() -> None:
    fake = FakeDocker()
    found = containers(fake)
    assert set(found) == {"console", "site-agent", "frigate", "sim"}
    assert found["console"] == ContainerSample("console", "a" * 12, "running", "healthy", 0, 80.0)
    assert found["frigate"].mem_mib == pytest.approx(1228.8)
    assert found["sim"].health == "none"
    assert found["sim"].mem_mib is None


def test_outbox_counts_reads_agent_and_tolerates_failure() -> None:
    fake = FakeDocker()
    fake.pending = [7]
    fake.dead = 2
    agent = containers(fake)["site-agent"]
    assert outbox_counts(fake, agent) == (7, 2)
    exec_call = fake.calls[-1]
    assert "mode=ro" in exec_call[-1]  # read-only open of the agent's DB
    assert outbox_counts(fake, None) == (None, None)

    def broken(_args: Sequence[str]) -> str:
        raise SoakError("exec failed")

    assert outbox_counts(broken, agent) == (None, None)


def _sample(
    minutes: int,
    pending: int | None = 0,
    restarts: int = 0,
    console_mem: float = 80.0,
    console_id: str = "a" * 12,
    health: str = "healthy",
    state: str = "running",
) -> Sample:
    return Sample(
        T0 + timedelta(minutes=minutes),
        {
            "console": ContainerSample("console", console_id, state, health, restarts, console_mem),
            "site-agent": ContainerSample("site-agent", "b" * 12, "running", "healthy", 0, 60.0),
        },
        pending,
        0,
    )


def test_summary_pass() -> None:
    summary = summarise([_sample(0, pending=3), _sample(5, pending=12), _sample(10, pending=0)])
    assert summary.verdict == "PASS"
    assert summary.max_pending == 12
    assert summary.final_pending == 0
    console = summary.services["console"]
    assert (console.mem_start, console.mem_end, console.mem_max) == (80.0, 80.0, 80.0)
    text = render_markdown(summary, Path("soak.csv"))
    assert text.startswith("# Soak summary: PASS")
    assert "| console | 0 | no | running | healthy | 0 | 80 | 80 | 80 |" in text
    assert "`soak.csv`" in text


def test_summary_fails_on_restart_recreate_down_and_undrained_outbox() -> None:
    summary = summarise([_sample(0), _sample(5, restarts=2, pending=4)])
    assert summary.verdict == "FAIL"
    assert "console restarted 2 time(s)" in summary.problems
    assert any("not drained" in p for p in summary.problems)

    recreated = summarise([_sample(0), _sample(5, console_id="f" * 12)])
    assert "console container was recreated" in recreated.problems

    down = summarise([_sample(0), _sample(5, state="exited")])
    assert "console is exited at the end" in down.problems

    unreadable = summarise([_sample(0), _sample(5, pending=None)])
    assert any("could not be read" in p for p in unreadable.problems)


def test_final_pending_overrides_last_reading() -> None:
    assert summarise([_sample(0), _sample(5, pending=3)], final_pending=0).verdict == "PASS"


def test_summary_warns_on_memory_growth_and_unhealthy_samples() -> None:
    summary = summarise([_sample(0), _sample(5, health="unhealthy"), _sample(10, console_mem=200)])
    assert summary.verdict == "WARN"
    assert any("memory grew 80 -> 200" in w for w in summary.warnings)
    assert any("unhealthy in 1 sample" in w for w in summary.warnings)
    # small growth is fine
    assert summarise([_sample(0), _sample(5, console_mem=120)]).verdict == "PASS"


def test_final_drain_check_takes_lowest_reading_and_stops_at_zero() -> None:
    fake = FakeDocker()
    fake.pending = [4, 2, 0, 9]
    sleeps: list[float] = []
    assert final_drain_check(fake, sleeps.append, checks=6, spacing_s=5) == 0
    assert sleeps == [5, 5]
    fake.pending = [3]
    assert final_drain_check(fake, lambda _s: None, checks=3) == 3


class FakeTime:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s

    def now(self) -> datetime:
        return T0 + timedelta(seconds=self.t)


def test_run_soak_samples_on_interval_and_writes_csv_and_summary(tmp_path: Path) -> None:
    fake, clock = FakeDocker(), FakeTime()
    out = tmp_path / "results" / "soak.csv"

    def restart_console_midway(args: Sequence[str]) -> str:
        if clock.t >= 1800:
            fake.services["console"]["restarts"] = 1
        return fake(args)

    summary = run_soak(
        1.0,
        out,
        interval_s=600,
        runner=restart_console_midway,
        now=clock.now,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    assert summary.samples == 7  # t = 0, 600, ..., 3600
    assert summary.verdict == "FAIL"
    assert summary.problems == ["console restarted 1 time(s)"]
    with out.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 7 * 4
    assert rows[0]["service"] == "console" and rows[0]["mem_mib"] == "80.0"
    assert {r["outbox_pending"] for r in rows} == {"0"}
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert md.startswith("# Soak summary: FAIL")


def test_run_soak_skips_failed_samples_and_errors_when_none(tmp_path: Path) -> None:
    fake, clock = FakeDocker(), FakeTime()
    fake.fail_ps = True
    with pytest.raises(SoakError):
        run_soak(
            0.1,
            tmp_path / "s.csv",
            interval_s=60,
            runner=fake,
            now=clock.now,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
    with pytest.raises(ValueError):
        run_soak(0, tmp_path / "s.csv", runner=fake)


def test_cli_soak_wires_arguments(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def fake_run(hours: float, out: Path, *, interval_s: float) -> Any:
        seen.update(hours=hours, out=out, interval_s=interval_s)
        return summarise([_sample(0)])

    monkeypatch.setattr("sitewatch.sim.cli.run_soak", fake_run)
    out = tmp_path / "soak.csv"
    assert main(["soak", "--hours", "0.5", "--out", str(out), "--interval", "60"]) == 0
    assert seen == {"hours": 0.5, "out": out, "interval_s": 60.0}


def test_final_summary_unreadable_outbox_fails_never_uses_last_sample() -> None:
    samples = [_sample(0, pending=0), _sample(5, pending=0)]
    summary = summarise(samples, final_pending=None, final=True)
    assert summary.verdict == "FAIL" and summary.final_pending is None
    assert summary.problems == ["final outbox state could not be read"]
    # interim summaries still use the last sample
    assert summarise(samples).verdict == "PASS"


def test_final_drain_check_tolerates_docker_errors() -> None:
    fake = FakeDocker()
    fake.fail_ps = True
    assert final_drain_check(fake, lambda _s: None, checks=3) is None
    calls: list[int] = []

    def flaky(args: Sequence[str]) -> str:
        if list(args[:2]) == ["docker", "ps"]:
            calls.append(1)
            if len(calls) == 1:
                raise SoakError("docker ps failed")
        return fake_ok(args)

    fake_ok = FakeDocker()
    fake_ok.pending = [0]
    assert final_drain_check(flaky, lambda _s: None, checks=3) == 0


def test_run_soak_final_check_error_still_writes_summary_and_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake, clock = FakeDocker(), FakeTime()
    out = tmp_path / "soak.csv"

    def docker_dies_at_the_end(args: Sequence[str]) -> str:
        if clock.t >= 600:
            raise SoakError("docker ps failed")
        return fake(args)

    summary = run_soak(
        600 / 3600,
        out,
        interval_s=300,
        runner=docker_dies_at_the_end,
        now=clock.now,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    assert summary.samples == 2  # t = 0, 300; the t = 600 sample failed
    assert summary.verdict == "FAIL"
    assert "final outbox state could not be read" in summary.problems
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert md.startswith("# Soak summary: FAIL") and "final outbox state could not be read" in md
    with out.open(encoding="utf-8") as fh:
        assert len(list(csv.DictReader(fh))) == 2 * 4

    def raising_check(*_a: Any, **_k: Any) -> int | None:
        raise SoakError("boom")

    monkeypatch.setattr("sitewatch.sim.soak.final_drain_check", raising_check)
    clock2 = FakeTime()
    summary = run_soak(
        0.1,
        tmp_path / "s2.csv",
        interval_s=600,
        runner=FakeDocker(),
        now=clock2.now,
        sleep=clock2.sleep,
        monotonic=clock2.monotonic,
    )
    assert summary.problems == ["final outbox state could not be read"]
    assert (tmp_path / "s2.md").read_text(encoding="utf-8").startswith("# Soak summary: FAIL")


def test_cli_soak_exits_1_when_final_state_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_run(hours: float, out: Path, *, interval_s: float) -> Any:
        return summarise([_sample(0)], final_pending=None, final=True)

    monkeypatch.setattr("sitewatch.sim.cli.run_soak", fake_run)
    assert main(["soak", "--hours", "0.5", "--out", str(tmp_path / "s.csv")]) == 1
