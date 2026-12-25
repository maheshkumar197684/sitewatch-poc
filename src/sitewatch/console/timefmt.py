"""US display format for every time and date the console shows.

12-hour clock with AM/PM and the zone abbreviation (`11:02 PM CST`, seconds where they are
shown: `11:02:05 PM CST`), dates as `MM/DD/YYYY`. Times are converted to the site's zone; no
zone (or an unknown one) shows UTC labelled `UTC`. Display only: API JSON, exports, ids and
filenames stay ISO/UTC. The browser twin is `Wardline.time` in static/js/common.js.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        # OSError: a tzdata directory name such as "America" (IsADirectory/PermissionError).
        return ZoneInfo("UTC")


def _local(value: datetime, tz: str | None) -> tuple[datetime, str]:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    try:
        local = value.astimezone(_zone(tz))
        return local, local.tzname() or "UTC"
    except (OverflowError, ValueError):
        # Extreme timestamps (e.g. year 9999 shifted east) cannot be converted: show UTC.
        return value.astimezone(UTC), "UTC"


def site_local(value: datetime, tz: str | None) -> datetime:
    """The time in the site's zone (UTC without one), for site-local file names."""
    return _local(value, tz)[0]


def us_time_parts(value: datetime, tz: str | None, seconds: bool = False) -> tuple[str, str]:
    """('11:00 PM', 'CST'): the clock time and the zone, for markup that styles them apart."""
    local, zone = _local(value, tz)
    hour = local.hour % 12 or 12
    clock = f"{hour}:{local.minute:02d}"
    if seconds:
        clock += f":{local.second:02d}"
    return f"{clock} {'AM' if local.hour < 12 else 'PM'}", zone


def us_time(value: datetime, tz: str | None, seconds: bool = False) -> str:
    """'11:00 PM CST' in the site's zone; midnight is 12:00 AM and noon 12:00 PM."""
    clock, zone = us_time_parts(value, tz, seconds)
    return f"{clock} {zone}"


def us_date(value: datetime, tz: str | None = None) -> str:
    """'12/23/2026': the calendar day in the site's zone (UTC without one)."""
    local, _ = _local(value, tz)
    return f"{local.month:02d}/{local.day:02d}/{local.year:04d}"
