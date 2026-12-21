from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from sitewatch.contracts import Heartbeat, IncidentUpsert, MotionTriggerBatch, Verdict, max_verdict
from tests.conftest import valid_incident_kwargs

NAIVE = datetime(2026, 12, 21, 23, 0)
AWARE = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)


def test_verdict_order():
    assert max_verdict(Verdict.REVIEW, Verdict.ALERT) is Verdict.ALERT
    assert max_verdict(Verdict.REVIEW, Verdict.DISMISSED) is Verdict.REVIEW
    assert [v.rank for v in (Verdict.DISMISSED, Verdict.REVIEW, Verdict.ALERT)] == [0, 1, 2]


def test_incident_upsert_rejects_naive_datetime():
    with pytest.raises(ValidationError):
        IncidentUpsert(**valid_incident_kwargs(started_at=NAIVE))


@pytest.mark.parametrize("field", ["ended_at", "condition_met_at", "updated_at"])
def test_incident_upsert_rejects_naive_optional_and_other_datetimes(field: str):
    with pytest.raises(ValidationError):
        IncidentUpsert(**valid_incident_kwargs(**{field: NAIVE}))


def test_incident_upsert_accepts_none_optionals():
    inc = IncidentUpsert(**valid_incident_kwargs(ended_at=None, condition_met_at=None))
    assert inc.ended_at is None


def test_incident_upsert_json_round_trip():
    inc = IncidentUpsert(**valid_incident_kwargs(ended_at=AWARE))
    assert IncidentUpsert.model_validate_json(inc.model_dump_json()) == inc


def test_incident_upsert_rejects_bad_priority():
    with pytest.raises(ValidationError):
        IncidentUpsert(**valid_incident_kwargs(priority="urgent"))


def test_heartbeat_rejects_naive_and_bad_status():
    ok = {
        "site_id": "s",
        "sent_at": AWARE,
        "cameras": {"front": "online"},
        "config_version": "v1",
        "config_error": None,
    }
    assert Heartbeat(**ok).cameras["front"] == "online"
    with pytest.raises(ValidationError):
        Heartbeat(**{**ok, "sent_at": NAIVE})
    with pytest.raises(ValidationError):
        Heartbeat(**{**ok, "cameras": {"front": "broken"}})


def test_motion_trigger_batch_rejects_naive_item():
    MotionTriggerBatch(site_id="s", camera="front", trigger_times=[AWARE])
    with pytest.raises(ValidationError):
        MotionTriggerBatch(site_id="s", camera="front", trigger_times=[AWARE, NAIVE])


def test_verdict_wire_values_are_uppercase():
    assert Verdict.ALERT.value == "ALERT"
    assert Verdict.ALERT == "ALERT"
    assert [v.value for v in Verdict] == ["DISMISSED", "REVIEW", "ALERT"]
    inc = IncidentUpsert(**valid_incident_kwargs())
    assert '"verdict":"ALERT"' in inc.model_dump_json()


@pytest.mark.parametrize("bad", ["a\n", "abc.", "abc\n", ".", "CON.", "a b"])
def test_incident_id_rejects_trailing_newline_and_dot(bad: str) -> None:
    from sitewatch.contracts import is_valid_incident_id

    assert is_valid_incident_id(bad) is False
