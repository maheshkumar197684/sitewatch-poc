from datetime import timedelta

from sitewatch.contracts import Verdict
from sitewatch.site_agent.config import Rule
from sitewatch.site_agent.incidents import IncidentTracker
from tests.conftest import FakeClock
from tests.site_agent.conftest import NIGHT, SITE, allow_rule, end, upd, with_rules

# --- brief tests -------------------------------------------------------------------------


def test_review_upgrades_to_alert_when_duration_met(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    first = t.on_object(upd("e1", "con_yard", "person", zones=["equipment_yard"], score=0.9))
    assert first[0].verdict is Verdict.REVIEW and first[0].seq == 1
    clock.advance(6)
    up = t.tick()
    assert (
        up[0].verdict is Verdict.ALERT
        and up[0].seq == 2
        and up[0].incident_id == first[0].incident_id
    )


def test_verdict_never_downgrades(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", zones=["equipment_yard"], score=0.9))
    clock.advance(6)
    t.tick()
    out = t.on_object(upd("e1", zones=[], score=0.9))  # walked out of the zone
    assert all(u.verdict is Verdict.ALERT for u in out + t.tick())


def test_objects_within_60s_group_into_one_incident(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    a = t.on_object(upd("e1"))
    t.on_object(end("e1"))
    clock.advance(40)
    b = t.on_object(upd("e2"))
    assert b[0].incident_id == a[0].incident_id and b[0].frigate_event_ids == ["e1", "e2"]


def test_gap_over_60s_starts_new_incident(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    a = t.on_object(upd("e1"))
    t.on_object(end("e1"))
    clock.advance(61)
    b = t.on_object(upd("e2"))
    assert b[0].incident_id != a[0].incident_id
    assert b[0].frigate_event_ids == ["e2"] and b[0].seq == 1


def test_stale_object_closes_incident(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1"))
    clock.advance(301)
    t.tick()
    clock.advance(61)
    closed = t.tick()
    assert closed[0].ended_at is not None


# --- ruling R3: stale marking --------------------------------------------------------------


def test_stale_marking_does_not_close_immediately_and_ended_at_is_last_real_activity(
    clock: FakeClock,
):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1"))
    clock.advance(10)
    t.on_object(upd("e1"))
    last_real = clock.now()
    clock.advance(301)
    assert all(u.ended_at is None for u in t.tick())  # marked stale, not closed yet
    clock.advance(30)
    assert t.tick() == []  # mark counts as activity: 30 s < 60 s
    clock.advance(31)
    closed = t.tick()
    assert len(closed) == 1 and closed[0].ended_at == last_real


def test_closed_incident_is_emitted_once(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    created = t.on_object(upd("e1"))
    t.on_object(end("e1"))
    clock.advance(60)
    closed = t.tick()
    assert closed[0].seq == created[0].seq + 1 and closed[0].ended_at == NIGHT
    clock.advance(600)
    assert t.tick() == []


def test_open_object_keeps_incident_open(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1"))
    clock.advance(120)
    t.on_object(upd("e1"))
    clock.advance(120)
    assert all(u.ended_at is None for u in t.tick())


def test_update_after_stale_mark_revives_object(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1"))
    clock.advance(301)
    t.tick()
    clock.advance(20)
    t.on_object(upd("e1"))
    clock.advance(61)
    assert all(u.ended_at is None for u in t.tick())  # e1 is live again


# --- ruling R4: DISMISSED emission suppression ---------------------------------------------


def test_dismissed_incident_emits_on_creation_and_close_only(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    created = t.on_object(upd("b1", label="bird", score=0.6))
    assert created[0].verdict is Verdict.DISMISSED and created[0].seq == 1
    clock.advance(5)
    assert t.on_object(upd("b2", label="bird", score=0.6)) == []  # new object: not emitted
    assert t.on_object(upd("b1", label="bird", score=0.95)) == []  # score up: not emitted
    assert t.tick() == []
    t.on_object(end("b1", label="bird"))
    t.on_object(end("b2", label="bird"))
    clock.advance(60)
    closed = t.tick()
    assert len(closed) == 1
    c = closed[0]
    assert c.verdict is Verdict.DISMISSED and c.seq == 2 and c.ended_at is not None
    assert c.frigate_event_ids == ["b1", "b2"] and c.top_score == 0.95
    assert c.reasons == ["bird not monitored"]


def test_dismissed_incident_emits_on_verdict_raise(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    created = t.on_object(upd("b1", label="bird"))
    clock.advance(5)
    raised = t.on_object(upd("p1", zones=["perimeter"]))
    assert raised[0].incident_id == created[0].incident_id
    assert raised[0].verdict is Verdict.REVIEW and raised[0].seq == 2
    assert raised[0].labels == ["bird", "person"]
    clock.advance(5)
    # REVIEW incidents emit every change, e.g. a new object.
    assert t.on_object(upd("b2", label="bird"))[0].seq == 3


# --- Task 5 carry: end with empty zones ------------------------------------------------------


def test_end_with_empty_zones_keeps_last_zones_and_alerts(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", zones=["equipment_yard"]))
    clock.advance(6)
    out = t.on_object(end("e1", zones=[]))  # Frigate end without zones, no tick in between
    assert out[0].verdict is Verdict.ALERT and out[0].rule_ids == ["CON-01"]
    assert t.objects["e1"].current_zones == frozenset({"equipment_yard"})
    assert t.objects["e1"].ended


def test_end_with_empty_zones_after_alert_does_not_downgrade(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", zones=["equipment_yard"]))
    clock.advance(6)
    assert t.tick()[0].verdict is Verdict.ALERT
    out = t.on_object(end("e1", zones=[]))
    assert all(u.verdict is Verdict.ALERT for u in out)
    clock.advance(30)
    assert t.tick() == []  # ended object is not re-evaluated
    clock.advance(30)
    closed = t.tick()
    assert closed[0].verdict is Verdict.ALERT and closed[0].ended_at is not None


def test_ended_object_is_not_reevaluated(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", zones=["equipment_yard"]))
    clock.advance(2)
    out = t.on_object(end("e1"))  # ended after 2 s: still only REVIEW
    assert all(u.verdict is Verdict.REVIEW for u in out)
    clock.advance(10)
    assert t.tick() == []  # a later tick must not turn the 2 s visit into 12 s


# --- unknown cameras / unknown events --------------------------------------------------------


def test_unknown_camera_is_ignored(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    assert t.on_object(upd("e1", camera="nope", zones=["equipment_yard"])) == []
    clock.advance(10)
    assert t.tick() == []


def test_update_for_unknown_event_is_treated_as_new(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    out = t.on_object(upd("e1", type_="update"))
    assert out[0].frigate_event_ids == ["e1"] and out[0].seq == 1


def test_new_message_creates_incident(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    out = t.on_object(upd("e1", type_="new"))
    assert out[0].site_id == "construction-b" and out[0].camera == "con_yard"
    assert out[0].labels == ["person"] and out[0].ended_at is None


def test_end_for_unknown_event_is_ignored(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    assert t.on_object(end("ghost")) == []
    assert t.tick() == []


# --- update_site ------------------------------------------------------------------------------


def test_update_site_keeps_existing_verdicts(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", zones=["equipment_yard"]))
    clock.advance(6)
    assert t.tick()[0].verdict is Verdict.ALERT
    t.update_site(with_rules(SITE, allow_rule("ALLOW-ALL")))
    clock.advance(1)
    out = t.tick() + t.on_object(upd("e1", zones=["equipment_yard"]))
    assert all(u.verdict is Verdict.ALERT for u in out)


def test_update_site_applies_new_rules_on_next_tick(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    first = t.on_object(upd("e1"))  # person outside any zone: REVIEW
    assert first[0].verdict is Verdict.REVIEW
    anywhere = Rule(id="ANY-01", description="person anywhere", objects=["person"])
    t.update_site(with_rules(SITE, anywhere))
    clock.advance(1)
    up = t.tick()
    assert up[0].verdict is Verdict.ALERT and "ANY-01" in up[0].rule_ids
    assert up[0].incident_id == first[0].incident_id


# --- aggregation, condition_met_at, top_score, demo_time ------------------------------------


def test_condition_met_at_set_on_first_review_and_reset_on_first_alert(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    review = t.on_object(upd("e1", zones=["equipment_yard"]))
    assert review[0].condition_met_at == NIGHT
    clock.advance(3)
    t.on_object(upd("e2"))  # still REVIEW: condition_met_at unchanged
    clock.advance(3)
    alert = t.tick()
    assert alert[0].verdict is Verdict.ALERT
    assert alert[0].condition_met_at == NIGHT + timedelta(seconds=6)
    clock.advance(5)
    later = t.on_object(upd("e3"))
    assert later[0].condition_met_at == NIGHT + timedelta(seconds=6)


def test_condition_met_at_none_while_dismissed(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    assert t.on_object(upd("b1", label="bird"))[0].condition_met_at is None


def test_top_score_emits_only_on_rise_of_at_least_005(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", score=0.9))
    assert t.on_object(upd("e1", score=0.93)) == []
    up = t.on_object(upd("e1", score=0.95))
    assert up[0].top_score == 0.95 and up[0].seq == 2
    assert t.on_object(upd("e1", score=0.97)) == []
    assert t.on_object(upd("e1", score=0.6)) == []  # never goes down either


def test_rule_ids_and_reasons_accumulate(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1"))  # "person, no matching rule"
    out = t.on_object(upd("e1", zones=["perimeter"]))  # CON-01 near miss: rule_ids change
    assert out[0].rule_ids == ["CON-01"]
    assert out[0].reasons[0] == "person, no matching rule"
    assert any(r.startswith("CON-01 not yet met") for r in out[0].reasons)


def test_times_come_from_clock_not_frigate(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    clock.advance(100)
    frigate_time = NIGHT + timedelta(days=3)  # skewed Frigate timestamp
    out = t.on_object(upd("e1", at=frigate_time))
    assert out[0].started_at == clock.now() and out[0].updated_at == clock.now()
    assert out[0].started_at.tzinfo is not None
    assert out[0].started_at.utcoffset() == timedelta(0)


def test_demo_time_follows_clock(clock: FakeClock):
    assert IncidentTracker(SITE, clock).on_object(upd("e1"))[0].demo_time is False

    class DemoFake(FakeClock):
        is_demo = True

    demo = IncidentTracker(SITE, DemoFake(NIGHT))
    assert demo.on_object(upd("e1"))[0].demo_time is True


def test_separate_cameras_get_separate_incidents(clock: FakeClock):
    two_cams = SITE.model_copy(
        update={"cameras": [*SITE.cameras, SITE.cameras[0].model_copy(update={"name": "gate"})]}
    )
    t = IncidentTracker(two_cams, clock)
    a = t.on_object(upd("e1"))
    b = t.on_object(upd("e2", camera="gate"))
    assert a[0].incident_id != b[0].incident_id and b[0].camera == "gate"


# --- trigger event id (snapshot target) ----------------------------------------------------


def test_trigger_event_id_is_the_object_that_first_raised_the_verdict(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    car = t.on_object(upd("car-1", label="car", zones=[]))
    assert car[0].verdict is Verdict.DISMISSED
    assert t.trigger_event_id(car[0].incident_id) is None
    clock.advance(5)
    person = t.on_object(upd("person-1", zones=["equipment_yard"]))
    assert person[0].incident_id == car[0].incident_id
    assert person[0].verdict is Verdict.REVIEW
    assert person[0].frigate_event_ids == ["car-1", "person-1"]
    assert t.trigger_event_id(person[0].incident_id) == "person-1"
    clock.advance(6)
    t.on_object(upd("person-2", zones=["equipment_yard"]))
    t.tick()  # raised to ALERT: the trigger stays the first REVIEW/ALERT object
    assert t.trigger_event_id(person[0].incident_id) == "person-1"


def test_trigger_event_id_readable_right_after_closing_tick(clock: FakeClock):
    t = IncidentTracker(SITE, clock)
    [first] = t.on_object(upd("e1", zones=["equipment_yard"]))
    t.on_object(end("e1"))
    clock.advance(61)
    closing = t.tick()
    assert closing[-1].ended_at is not None
    assert t.trigger_event_id(first.incident_id) == "e1"  # still readable after eviction
    clock.advance(1)
    t.tick()
    assert t.trigger_event_id(first.incident_id) is None  # forgotten on the next tick
    assert t.trigger_event_id("no-such-incident") is None
