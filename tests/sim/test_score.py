from datetime import UTC, datetime, timedelta

import pytest

from sitewatch.console.db import NoiseMetrics
from sitewatch.sim.footage import LabelEvent, Labels, RunEntry
from sitewatch.sim.score import IncidentView, score

T0 = datetime(2026, 12, 22, 5, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=1)

RUN = [
    RunEntry(clip="con_yard_night.mp4", camera="con_yard", wall_start=T0),
    RunEntry(clip="ret_loiter.mp4", camera="ret_entrance", wall_start=T0 + timedelta(seconds=30)),
]
LABELS_DUE = {"con-intruder-1": 8.0, "ret-loiter-1": 40.0}
LABELS = {
    "con_yard_night.mp4": Labels(
        events=[
            LabelEvent("con-intruder-1", "real", "intruder", 10, 30, "ALERT", 8.0),
            LabelEvent("con-cat-1", "noise", "cat", 50, 60, "DISMISSED", None),
        ]
    ),
    "ret_loiter.mp4": Labels(
        events=[LabelEvent("ret-loiter-1", "real", "loiterer", 20, 50, "ALERT", 40.0)]
    ),
}
# Absolute offsets from T0 for the run entries' events.
ABS = {"con-intruder-1": 10.0, "ret-loiter-1": 30 + 20.0}


def _inc(
    verdict: str,
    cam: str,
    at: float,
    dur: float = 10,
    first_alert_received: float | None = None,
    iid: str | None = None,
    skew: bool = False,
    ended: bool = True,
) -> IncidentView:
    start = T0 + timedelta(seconds=at)
    return IncidentView(
        incident_id=iid or f"{verdict}-{cam}-{at}",
        camera=cam,
        verdict=verdict,
        started_at=start,
        ended_at=start + timedelta(seconds=dur) if ended else None,
        first_alert_received_at=(
            T0 + timedelta(seconds=first_alert_received)
            if first_alert_received is not None
            else (start + timedelta(seconds=2) if verdict == "ALERT" else None)
        ),
        clock_skew=skew,
    )


def alert(cam: str, at: float, **kw: object) -> IncidentView:
    return _inc("ALERT", cam, at, **kw)  # type: ignore[arg-type]


def review(cam: str, at: float, **kw: object) -> IncidentView:
    return _inc("REVIEW", cam, at, **kw)  # type: ignore[arg-type]


def noise(n: int) -> NoiseMetrics:
    return NoiseMetrics(motion_triggers=n)


def test_caught_missed_and_false_alert() -> None:
    r = score(
        RUN,
        LABELS,
        incidents=[alert(cam="con_yard", at=+12), alert(cam="wh_dock", at=+300)],
        noise=noise(412),
        now=NOW,
    )
    assert r.caught == 1 and r.missed == ["ret-loiter-1"] and r.false_alerts == 1


def test_review_does_not_satisfy_expected_alert() -> None:
    r = score(RUN, LABELS, incidents=[review(cam="con_yard", at=+12)], noise=noise(10), now=NOW)
    assert "con-intruder-1" in r.missed


def test_latency_measured_from_alert_due() -> None:
    r = score(
        RUN,
        LABELS,
        incidents=[alert(cam="con_yard", at=+12, first_alert_received=+14.5)],
        noise=noise(1),
        now=NOW,
    )
    assert r.latency_max_s == pytest.approx(14.5 - LABELS_DUE["con-intruder-1"])
    assert r.latency_p50_s == pytest.approx(6.5)


def test_reduction() -> None:
    incs = [alert(cam="con_yard", at=12 + i * 100, iid=f"a{i}") for i in range(5)]
    r = score(RUN, LABELS, incidents=incs, noise=noise(412), now=NOW)
    assert r.reduction == pytest.approx(1 - 5 / 412)
    assert r.to_check_reduction == pytest.approx(1 - 5 / 412)


def test_to_check_reduction_counts_review() -> None:
    incs = [alert(cam="con_yard", at=12), review(cam="wh_dock", at=500)]
    r = score(RUN, LABELS, incidents=incs, noise=noise(100), now=NOW)
    assert r.reduction == pytest.approx(0.99)
    assert r.to_check_reduction == pytest.approx(0.98)


def test_zero_motion_triggers_is_none_not_error() -> None:
    r = score(RUN, LABELS, incidents=[alert(cam="con_yard", at=12)], noise=noise(0), now=NOW)
    assert r.reduction is None and r.to_check_reduction is None
    assert r.targets["reduction"].status == "n/a"


def test_exact_tolerance_boundary_overlaps() -> None:
    # event 10..30 -> window 5..35; incident ending exactly at 5 / starting exactly at 35.
    before = alert(cam="con_yard", at=-5, dur=10, iid="b")
    after = alert(cam="con_yard", at=35, dur=10, iid="a")
    r = score(RUN, LABELS, incidents=[before, after], noise=noise(5), now=NOW)
    assert r.caught == 1 and r.false_alerts == 0
    just_outside = alert(cam="con_yard", at=-5.01, dur=10, iid="x")
    r2 = score(RUN, LABELS, incidents=[just_outside], noise=noise(5), now=NOW)
    assert "con-intruder-1" in r2.missed and r2.false_alerts == 1


def test_alert_on_noise_event_is_false_alert() -> None:
    r = score(RUN, LABELS, incidents=[alert(cam="con_yard", at=52, dur=4)], noise=noise(5), now=NOW)
    assert r.false_alerts == 1 and r.false_alert_ids == ["ALERT-con_yard-52"]


def test_one_incident_covering_two_real_events_catches_both() -> None:
    labels = {
        "c.mp4": Labels(
            events=[
                LabelEvent("e1", "real", "a", 10, 20, "ALERT", 12.0),
                LabelEvent("e2", "real", "b", 22, 30, "ALERT", 24.0),
            ]
        )
    }
    run = [RunEntry(clip="c.mp4", camera="con_yard", wall_start=T0)]
    r = score(run, labels, [alert(cam="con_yard", at=11, dur=20)], noise(3), now=NOW)
    assert r.caught == 2 and r.missed == [] and r.false_alerts == 0


def test_open_incident_uses_injected_now() -> None:
    inc = alert(cam="con_yard", at=900, dur=0, ended=False)
    assert inc.ended_at is None
    # Open since +900 s: no real event that late, so it is a false alert; but one open
    # since +12 s covers the intruder only because "now" is later than the event window.
    r = score(RUN, LABELS, [alert(cam="con_yard", at=12, ended=False)], noise(5), now=NOW)
    assert r.caught == 1
    r2 = score(RUN, LABELS, [inc], noise(5), now=T0 + timedelta(seconds=800))
    assert r2.false_alerts == 1 and r2.caught == 0
    # now before the window start: interval is [start, now] with end < start -> no overlap
    r3 = score(RUN, LABELS, [alert(cam="con_yard", at=12, ended=False)], noise(5), now=T0)
    assert r3.caught == 0


def test_clock_skew_incident_counts_for_caught_but_not_latency() -> None:
    skewed = alert(cam="con_yard", at=12, first_alert_received=900, skew=True, iid="skewed")
    r = score(RUN, LABELS, [skewed], noise(5), now=NOW)
    assert r.caught == 1
    assert r.latency_max_s is None and r.latency_p50_s is None
    assert r.clock_skew_incident_ids == ["skewed"]
    ev = next(e for e in r.per_event if e.event_id == "con-intruder-1")
    assert ev.times_approximate and ev.latency_s is None


def test_latency_uses_alerts_only() -> None:
    labels = {
        "c.mp4": Labels(events=[LabelEvent("e1", "real", "a", 10, 20, "REVIEW", 12.0)]),
    }
    run = [RunEntry(clip="c.mp4", camera="con_yard", wall_start=T0)]
    r = score(run, labels, [review(cam="con_yard", at=11)], noise(3), now=NOW)
    assert r.caught == 1 and r.latency_max_s is None


def test_higher_verdict_satisfies_expected_review() -> None:
    labels = {"c.mp4": Labels(events=[LabelEvent("e1", "real", "a", 10, 20, "REVIEW", 12.0)])}
    run = [RunEntry(clip="c.mp4", camera="con_yard", wall_start=T0)]
    assert score(run, labels, [alert(cam="con_yard", at=11)], noise(3), now=NOW).caught == 1


def test_small_sample_recall_is_insufficient() -> None:
    r = score(RUN, LABELS, [alert(cam="con_yard", at=12)], noise(5), now=NOW)
    assert r.real_events == 2 and r.targets["recall"].status == "insufficient_sample"
    assert r.clips == 2 and r.labelled_events == 3
    assert "Measured on 3 labeled events (2 real) in 2 clips" in r.sample_statement
    assert "not field data" in r.sample_statement


def test_report_copy_is_us_typography() -> None:
    r = score(RUN, LABELS, [alert(cam="con_yard", at=12)], noise(5), now=NOW)
    assert r.sample_statement.endswith("in 2 clips \u2013 test footage, not field data.")
    assert "labelled" not in r.sample_statement
    targets = {k: t.target for k, t in r.targets.items()}
    assert targets["recall"] == "\u2265 95%, and every staged intruder"
    assert targets["reduction"] == "\u2265 90%"
    assert targets["false_alert_rate"] == "\u2264 5% of ALERTs"
    assert targets["latency"] == "\u2264 5 s"
    assert all("labelled" not in t.label for t in r.targets.values())


def _big() -> tuple[list[RunEntry], dict[str, Labels]]:
    events = [LabelEvent(f"e{i}", "real", "x", 10, 20, "ALERT", 12.0) for i in range(5)]
    labels = {f"c{i}.mp4": Labels(events=[events[i]]) for i in range(5)}
    run = [
        RunEntry(clip=f"c{i}.mp4", camera="con_yard", wall_start=T0 + timedelta(minutes=10 * i))
        for i in range(5)
    ]
    return run, labels


def test_targets_pass_and_fail() -> None:
    run, labels = _big()
    incs = [
        alert(cam="con_yard", at=600 * i + 11, first_alert_received=600 * i + 14) for i in range(5)
    ]
    r = score(run, labels, incs, noise(1000), now=NOW + timedelta(hours=2))
    assert r.targets["recall"].status == "pass"
    assert r.targets["false_alert_rate"].status == "pass"
    assert r.targets["reduction"].status == "pass"
    assert r.targets["latency"].status == "pass"
    r2 = score(run, labels, incs[:4], noise(1000), now=NOW)
    assert r2.recall == pytest.approx(0.8)
    assert r2.targets["recall"].status == "fail"


def test_latency_target_fails_over_5s() -> None:
    run, labels = _big()
    incs = [
        alert(cam="con_yard", at=600 * i + 11, first_alert_received=600 * i + 20) for i in range(5)
    ]
    r = score(run, labels, incs, noise(1000), now=NOW)
    assert r.targets["latency"].status == "fail"


def test_no_alerts_gives_none_rates() -> None:
    r = score(RUN, LABELS, [], noise(10), now=NOW)
    assert r.false_alert_rate is None and r.latency_p50_s is None
    assert r.caught == 0 and r.recall == 0.0


def test_no_real_events_recall_none() -> None:
    r = score([RUN[0]], {"con_yard_night.mp4": Labels(events=[])}, [], noise(1), now=NOW)
    assert r.recall is None and r.real_events == 0


def test_missing_labels_is_an_error() -> None:
    from sitewatch.sim.score import ScoreError

    with pytest.raises(ScoreError, match="con_yard_night.mp4"):
        score(RUN, {}, [], noise(1), now=NOW)


def test_fragmented_alerts_on_one_event_are_duplicates() -> None:
    incs = [alert("con_yard", 12 + 4 * k, dur=3, iid=f"frag{k}") for k in range(5)]
    r = score(RUN, LABELS, incs, noise(100), now=NOW)
    assert r.caught == 1 and r.false_alerts == 0
    assert r.duplicate_alerts == 4 and len(r.duplicate_alert_ids) == 4
    assert r.per_event[0].incident_id not in r.duplicate_alert_ids
    assert r.alerts == 5 and r.reduction == pytest.approx(0.95)


def test_alert_catching_two_events_is_not_a_duplicate() -> None:
    labels = {
        "c.mp4": Labels(
            events=[
                LabelEvent("e1", "real", "a", 10, 20, "ALERT", 12.0),
                LabelEvent("e2", "real", "b", 22, 30, "ALERT", 24.0),
            ]
        )
    }
    run = [RunEntry(clip="c.mp4", camera="con_yard", wall_start=T0)]
    r = score(run, labels, [alert("con_yard", 11, dur=20)], noise(3), now=NOW)
    assert r.duplicate_alerts == 0


def test_false_alert_on_noise_event_is_named() -> None:
    r = score(RUN, LABELS, [alert("con_yard", 52, dur=4, iid="inc-9")], noise(5), now=NOW)
    assert r.false_alert_notes == ["inc-9 on noise con-cat-1: cat"]
    assert r.duplicate_alerts == 0


def test_markdown_report_carries_the_product_name() -> None:
    from sitewatch.sim.score import render_markdown

    r = score(RUN, LABELS, [alert(cam="con_yard", at=12)], noise(5), now=NOW)
    text = render_markdown(r)
    assert text.startswith("# Wardline scoring report\n")
    assert "SiteWatch" not in text
