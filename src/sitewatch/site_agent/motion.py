"""Motion trigger counter: the "old way" number (every motion alarm a plain NVR would raise).

A trigger is counted on an OFF->ON transition of a camera's motion signal, but only if at
least `rearm_s` seconds have passed since the last *counted* trigger on that camera (a
typical NVR alarm re-arm delay). The first ON ever seen on a camera counts. Repeated ON
messages without an OFF in between never count.
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass
class _CameraMotion:
    active: bool = False
    last_counted: datetime | None = None


class MotionTriggerCounter:
    def __init__(self, rearm_s: int = 30) -> None:
        self._rearm_s = rearm_s
        self._cameras: dict[str, _CameraMotion] = {}

    def on_motion(self, camera: str, active: bool, at: datetime) -> bool:
        """Record a motion signal; return True if it counts as a new motion trigger."""
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("on_motion requires an aware datetime")
        state = self._cameras.setdefault(camera, _CameraMotion())
        was_active = state.active
        state.active = active
        if not active or was_active:
            return False
        last = state.last_counted
        if last is not None and (at - last).total_seconds() < self._rearm_s:
            return False
        state.last_counted = at
        return True
