"""Frigate container healthcheck (compose mounts it read-only; runs with Frigate's python3).

Healthy = Frigate loaded the real config (not safe mode) and every enabled camera's capture
process is alive.

Frigate 0.18.4 does not restart a capture process that dies. If the kernel OOM-kills one at the
compose mem_limit (R51), that camera goes blind, while /api/stats and MQTT keep reporting its
last camera_fps. The site agent would then still show the camera online. When the same capture
process is seen dead on two consecutive checks (about 15 s apart, so a stats refresh cannot
cause it), this check stops the container's init. Docker's restart policy then starts Frigate
again, and the camera shows offline during the restart instead of staying silently blind.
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
    with urllib.request.urlopen(API + path, timeout=4) as resp:
        return json.load(resp)


def main() -> int:
    config: dict[str, Any] = get("/config")
    if config.get("safe_mode") is not False:
        return 1
    cameras: dict[str, dict[str, Any]] = config.get("cameras") or {}
    stats: dict[str, dict[str, Any]] = get("/stats").get("cameras") or {}
    dead: list[str] = []
    for name, cam in stats.items():
        pid = cam.get("capture_pid")
        if not pid or not cameras.get(name, {}).get("enabled", True):
            continue
        if not os.path.exists(f"/proc/{pid}"):
            dead.append(f"{name}:{pid}")
    previous: set[str] = set()
    if os.path.exists(MARK):
        with open(MARK, encoding="ascii") as f:
            previous = set(f.read().split())
    if not dead:
        if previous:
            os.remove(MARK)
        return 0
    if previous & set(dead):
        # The message ends up in `docker inspect` (health log); the restart in `docker events`.
        print(f"capture process gone ({' '.join(dead)}); restarting the container")
        os.remove(MARK)
        os.kill(1, signal.SIGTERM)
        return 1
    with open(MARK, "w", encoding="ascii") as f:
        f.write(" ".join(dead))
    print(f"capture process gone ({' '.join(dead)}); restarting if still gone at the next check")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # any API error = unhealthy, never a crash trace
        print(f"unhealthy: {exc}")
        sys.exit(1)
