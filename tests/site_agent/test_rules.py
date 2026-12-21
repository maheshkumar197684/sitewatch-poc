from dataclasses import replace
from datetime import datetime

import pytest

from sitewatch.contracts import Verdict
from sitewatch.site_agent.config import Rule, Schedule, TimeWindow
from sitewatch.site_agent.rules import evaluate
from tests.site_agent.conftest import (
    DAY_NOON,
    NIGHT,
    SITE,
    allow_rule,
    obj,
    person,
    review_rule,
    with_rules,
)


def test_person_in_yard_long_enough_alerts():
    e = evaluate(person(zones={"equipment_yard"}, score=0.91, in_zone_s=12), SITE, NIGHT)
    assert e.verdict is Verdict.ALERT and e.rule_ids == ("CON-01",) and e.priority == "high"


def test_person_not_long_enough_is_review_not_dismissed():
    e = evaluate(person(zones={"equipment_yard"}, score=0.91, in_zone_s=2), SITE, NIGHT)
    assert e.verdict is Verdict.REVIEW and "2 s < 5 s" in e.reasons[0]


def test_low_score_person_is_review():
    assert (
        evaluate(person(zones={"perimeter"}, score=0.62, in_zone_s=30), SITE, NIGHT).verdict
        is Verdict.REVIEW
    )


def test_person_with_no_matching_rule_during_monitoring_is_review():
    e = evaluate(person(zones=set(), score=0.9, in_zone_s=0), SITE, NIGHT)
    assert e.verdict is Verdict.REVIEW and e.reasons == ("person, no matching rule",)


def test_person_in_daytime_is_dismissed_with_reason():
    e = evaluate(
        person(zones={"perimeter"}, score=0.95, in_zone_s=60, now=DAY_NOON), SITE, DAY_NOON
    )
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("outside monitoring schedule",)


def test_bird_is_dismissed():
    e = evaluate(obj("bird", score=0.8), SITE, NIGHT)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("bird not monitored",)


def test_allow_rule_suppresses_person():
    site = with_rules(SITE, allow_rule("SHIFT-1", zones=["perimeter"]))
    e = evaluate(person(zones={"perimeter"}, score=0.95, in_zone_s=60), site, NIGHT)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("allowed by SHIFT-1",)


def test_highest_verdict_wins_and_all_rules_listed():
    site = with_rules(SITE, review_rule("CON-R", zones=["perimeter"]))
    e = evaluate(person(zones={"perimeter"}, score=0.95, in_zone_s=60), site, NIGHT)
    assert e.verdict is Verdict.ALERT and set(e.rule_ids) == {"CON-01", "CON-R"}
    assert e.rule_ids[0] == "CON-01"


def test_unconfirmed_person_is_review_never_alert():
    e = evaluate(
        person(zones={"perimeter"}, score=0.9, in_zone_s=60, false_positive=True), SITE, NIGHT
    )
    assert e.verdict is Verdict.REVIEW
    assert "unconfirmed detection" in e.reasons[0]


def test_unconfirmed_non_person_is_dismissed():
    e = evaluate(obj("car", zones={"equipment_yard"}, false_positive=True), SITE, NIGHT)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("unconfirmed detection",)


def test_car_in_equipment_yard_at_night_alerts_con02():
    e = evaluate(obj("car", score=0.9, zones={"equipment_yard"}, in_zone_s=10), SITE, NIGHT)
    assert e.verdict is Verdict.ALERT and e.rule_ids == ("CON-02",)


def test_low_score_person_is_dismissed_with_score_reason():
    e = evaluate(person(zones={"perimeter"}, score=0.4, in_zone_s=60), SITE, NIGHT)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("score 0.40 below 0.50",)


def test_both_failures_listed_score_first():
    e = evaluate(person(zones={"equipment_yard"}, score=0.62, in_zone_s=2), SITE, NIGHT)
    assert e.reasons == ("CON-01 not yet met (score 0.62 < 0.70; present 2 s < 5 s)",)


def test_rule_with_own_schedule_fires_outside_site_schedule():
    day = Schedule(windows=[TimeWindow(start="09:00", end="17:00")])  # pyright: ignore[reportArgumentType]
    rule = Rule(id="CARE-1", description="daytime watch", objects=["person"], schedule=day)
    site = with_rules(SITE, rule)
    e = evaluate(person(zones=set(), score=0.9, in_zone_s=0, now=DAY_NOON), site, DAY_NOON)
    assert e.verdict is Verdict.ALERT and e.rule_ids == ("CARE-1",)


def test_allow_rule_on_another_camera_does_not_suppress():
    site = with_rules(SITE, allow_rule("OTHER", cameras=["con_yard2"]))
    # camera mismatch -> not in scope (config validation is bypassed via model_copy)
    e = evaluate(person(zones={"perimeter"}, score=0.95, in_zone_s=60), site, NIGHT)
    assert e.verdict is Verdict.ALERT


def test_ended_object_duration_stops_at_last_seen():
    state = person(zones={"equipment_yard"}, score=0.9, in_zone_s=60)
    ended = replace(state, ended=True, last_seen=state.zone_entered_at["equipment_yard"])
    e = evaluate(ended, SITE, NIGHT)
    assert e.verdict is Verdict.REVIEW and "present 0 s < 5 s" in e.reasons[0]


def test_naive_now_rejected():
    with pytest.raises(ValueError):
        evaluate(person(zones=set(), score=0.9, in_zone_s=0), SITE, datetime(2026, 12, 21, 23))


def test_non_person_duration_gated_rule_reports_duration_not_score():
    rule = Rule(
        id="CAR-D",
        description="car lingering",
        objects=["car"],
        zones=["perimeter"],
        min_duration_s=30,
    )
    site = with_rules(SITE, rule)
    e = evaluate(obj("car", score=0.9, zones={"perimeter"}, in_zone_s=2), site, NIGHT)
    assert e.verdict is Verdict.DISMISSED
    assert e.reasons == ("CAR-D not yet met (present 2 s < 30 s)",)
