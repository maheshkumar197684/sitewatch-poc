"""US display format for times and dates: 12-hour with AM/PM and the zone, MM/DD/YYYY."""

from datetime import UTC, datetime, timedelta, timezone

from sitewatch.console.timefmt import us_date, us_time, us_time_parts
from sitewatch.console.web import _env

CHI = "America/Chicago"
# 2026-12-24 05:00 UTC is 11:00 PM on 12/23 in Chicago (CST, UTC-6).
EVENING = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)


def test_evening_in_site_zone() -> None:
    assert us_time(EVENING, CHI) == "11:00 PM CST"


def test_midnight_is_12_am_and_noon_is_12_pm() -> None:
    assert us_time(datetime(2026, 12, 24, 6, 0, tzinfo=UTC), CHI) == "12:00 AM CST"
    assert us_time(datetime(2026, 12, 24, 18, 0, tzinfo=UTC), CHI) == "12:00 PM CST"
    assert us_time(datetime(2026, 12, 24, 0, 0, tzinfo=UTC), None) == "12:00 AM UTC"
    assert us_time(datetime(2026, 12, 24, 12, 0, tzinfo=UTC), None) == "12:00 PM UTC"
    assert us_time(datetime(2026, 12, 24, 0, 59, 59, tzinfo=UTC), None, True) == "12:59:59 AM UTC"


def test_no_leading_zero_on_the_hour() -> None:
    assert us_time(datetime(2026, 12, 24, 15, 2, tzinfo=UTC), CHI) == "9:02 AM CST"


def test_seconds_variant() -> None:
    assert us_time(EVENING + timedelta(seconds=5), CHI, seconds=True) == "11:00:05 PM CST"


def test_no_zone_is_utc_labelled_utc() -> None:
    assert us_time(EVENING, None) == "5:00 AM UTC"
    assert us_time(EVENING, "") == "5:00 AM UTC"


def test_unknown_zone_falls_back_to_utc() -> None:
    assert us_time(EVENING, "Not/AZone") == "5:00 AM UTC"


def test_daylight_time_abbreviation() -> None:
    summer = datetime(2026, 7, 1, 3, 30, tzinfo=UTC)
    assert us_time(summer, CHI) == "10:30 PM CDT"


def test_other_offsets_are_converted() -> None:
    plus2 = datetime(2026, 12, 24, 7, 0, tzinfo=timezone(timedelta(hours=2)))
    assert us_time(plus2, None) == "5:00 AM UTC"


def test_extreme_timestamp_shows_utc() -> None:
    far = datetime(9999, 12, 31, 23, 30, tzinfo=UTC)
    assert us_time(far, "Asia/Tokyo") == "11:30 PM UTC"
    assert us_date(far, "Asia/Tokyo") == "12/31/9999"


def test_parts_split_time_and_zone() -> None:
    assert us_time_parts(EVENING, CHI) == ("11:00 PM", "CST")
    assert us_time_parts(EVENING, None, seconds=True) == ("5:00:00 AM", "UTC")


def test_us_date_is_the_local_calendar_day() -> None:
    assert us_date(EVENING, CHI) == "12/23/2026"
    assert us_date(EVENING, None) == "12/24/2026"
    assert us_date(datetime(2026, 1, 5, 12, tzinfo=UTC), None) == "01/05/2026"


def test_jinja_filters_are_registered() -> None:
    tpl = _env.from_string(
        "{{ t | us_time('America/Chicago') }}|{{ t | us_time(none, true) }}|{{ t | us_date }}"
    )
    assert tpl.render(t=EVENING) == "11:00 PM CST|5:00:00 AM UTC|12/24/2026"


def test_directory_zone_name_falls_back_to_utc() -> None:
    # "America" and "US" are tzdata directories: ZoneInfo raises an OSError for them.
    assert us_time(EVENING, "America") == "5:00 AM UTC"
    assert us_time(EVENING, "US") == "5:00 AM UTC"
    assert us_date(EVENING, "America") == "12/24/2026"
