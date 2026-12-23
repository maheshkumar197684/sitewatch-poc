"""Frigate container healthcheck (compose mounts it read-only; runs with Frigate's python3).

Healthy = Frigate loaded the real config (not safe mode) and every enabled camera's capture
process (`capture_pid` in /api/stats) and detection process (`pid`, frigate.process:<cam>) is
alive.

Frigate 0.18.4 restarts neither process when it dies. If the kernel OOM-kills one at the compose
mem_limit (R51), that camera goes blind or stops detecting, while /api/stats and MQTT keep
reporting its camera_fps. The site agent would then still show the camera online. When the same
process is seen dead on two consecutive checks (about 15 s apart, so a stats refresh cannot
cause it), this check stops the container's init. Docker's restart policy then starts Frigate
again, and the camera shows offline during the restart instead of staying silently blind.

The marker lives in the container's writable layer, which survives a restart, and pids are
reused after one. So it records PID 1's start time and is ignored after a fresh start.
"""

import json
import os
import signal
import sys
import urllib.request
from typing import Any

API = "http://127.0.0.1:5000/api"
MARK = "/tmp/sitewatch-dead-capture"


def get(path: str) -> Any:
    # Two calls must fit the compose healthcheck timeout (10 s).
    with urllib.request.urlopen(API + path, timeout=4) as resp:
        return json.load(resp)


def init_start() -> str:
    """PID 1's start time (clock ticks since boot): changes whenever the container restarts."""
    with open("/proc/1/stat", encoding="ascii") as f:
        return "init=" + f.read().rsplit(")", 1)[1].split()[19]


def main() -> int:
    config: dict[str, Any] = get("/config")
    if config.get("safe_mode") is not False:
        return 1
    cameras: dict[str, dict[str, Any]] = config.get("cameras") or {}
    stats: dict[str, dict[str, Any]] = get("/stats").get("cameras") or {}
    dead: list[str] = []
    for name, cam in stats.items():
        if not cameras.get(name, {}).get("enabled", True):
            continue
        for kind, key in (("capture", "capture_pid"), ("detect", "pid")):
            pid = cam.get(key)
            if pid and not os.path.exists(f"/proc/{pid}"):
                dead.append(f"{kind}:{name}:{pid}")
    boot = init_start()
    previous: set[str] = set()
    if os.path.exists(MARK):
        with open(MARK, encoding="ascii") as f:
            tokens = f.read().split()
        if tokens[:1] == [boot]:
            previous = set(tokens[1:])
    if not dead:
        if previous:
            os.remove(MARK)
        return 0
    if previous & set(dead):
        # The message ends up in `docker inspect` (health log); the restart in `docker events`.
        print(f"camera process gone ({' '.join(dead)}); restarting the container")
        os.remove(MARK)
        os.kill(1, signal.SIGTERM)
        return 1
    with open(MARK, "w", encoding="ascii") as f:
        f.write(" ".join([boot, *dead]))
    print(f"camera process gone ({' '.join(dead)}); restarting if still gone at the next check")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # any API error = unhealthy, never a crash trace
        print(f"unhealthy: {exc}")
        sys.exit(1)
