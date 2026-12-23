"""config/frigate/healthcheck.py: safe mode, and restart only when a capture process stays dead."""

import importlib.util
import signal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ALL = {10, 11, 20, 21}
SCRIPT = Path(__file__).resolve().parents[1] / "config/frigate/healthcheck.py"


@pytest.fixture
def hc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("frigate_healthcheck", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "MARK", str(tmp_path / "mark"))
    mod.kills = []  # type: ignore[attr-defined]
    mod.boot = "init=100"  # type: ignore[attr-defined]
    monkeypatch.setattr(mod, "init_start", lambda: mod.boot)  # type: ignore[attr-defined]
    monkeypatch.setattr(mod.os, "kill", lambda pid, sig: mod.kills.append((pid, sig)))  # type: ignore[attr-defined]
    return mod


def _api(
    monkeypatch: pytest.MonkeyPatch,
    mod: ModuleType,
    *,
    alive: set[int],
    safe_mode: bool = False,
    enabled: bool = True,
) -> None:
    responses: dict[str, Any] = {
        "/config": {
            "safe_mode": safe_mode,
            "cameras": {"a": {"enabled": True}, "b": {"enabled": enabled}},
        },
        # capture_pid = frigate.capture:<cam>, pid = frigate.process:<cam> (detection).
        "/stats": {
            "cameras": {
                "a": {"capture_pid": 10, "pid": 11},
                "b": {"capture_pid": 20, "pid": 21},
            }
        },
    }
    monkeypatch.setattr(mod, "get", lambda path: responses[path])
    real_exists = mod.os.path.exists

    def exists(p: str) -> bool:
        if p.startswith("/proc/"):
            return int(p.removeprefix("/proc/")) in alive
        return real_exists(p)

    monkeypatch.setattr(mod.os.path, "exists", exists)


def test_healthy_when_all_capture_processes_alive(hc: ModuleType, monkeypatch) -> None:
    _api(monkeypatch, hc, alive=ALL)
    assert hc.main() == 0
    assert hc.kills == []


def test_safe_mode_is_unhealthy(hc: ModuleType, monkeypatch) -> None:
    _api(monkeypatch, hc, alive=ALL, safe_mode=True)
    assert hc.main() == 1
    assert hc.kills == []


def test_dead_capture_restarts_only_on_second_check(hc: ModuleType, monkeypatch) -> None:
    _api(monkeypatch, hc, alive={10, 11, 21})
    assert hc.main() == 1
    assert hc.kills == []
    assert hc.main() == 1
    assert hc.kills == [(1, signal.SIGTERM)]


def test_recovered_capture_clears_the_mark(hc: ModuleType, monkeypatch) -> None:
    _api(monkeypatch, hc, alive={10, 11, 21})
    assert hc.main() == 1
    _api(monkeypatch, hc, alive=ALL)
    assert hc.main() == 0
    _api(monkeypatch, hc, alive={10, 11, 21})
    assert hc.main() == 1
    assert hc.kills == []


def test_disabled_camera_is_ignored(hc: ModuleType, monkeypatch) -> None:
    _api(monkeypatch, hc, alive={10, 11, 21}, enabled=False)
    assert hc.main() == 0
    assert hc.main() == 0
    assert hc.kills == []


def test_dead_detection_process_restarts_on_second_check(hc: ModuleType, monkeypatch) -> None:
    # Capture alive (camera_fps keeps flowing) but the camera's detection process is gone.
    _api(monkeypatch, hc, alive={10, 11, 20})
    assert hc.main() == 1
    assert hc.kills == []
    assert hc.main() == 1
    assert hc.kills == [(1, signal.SIGTERM)]


def test_mark_from_before_a_container_restart_is_ignored(hc: ModuleType, monkeypatch) -> None:
    _api(monkeypatch, hc, alive={10, 11, 21})
    assert hc.main() == 1
    hc.boot = "init=200"  # container restarted; the same pid may be reused and dead again
    assert hc.main() == 1
    assert hc.kills == []
    assert hc.main() == 1
    assert hc.kills == [(1, signal.SIGTERM)]
