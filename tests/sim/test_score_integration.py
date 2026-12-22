"""End to end: seed incidents via the real ingest API, score with the real CLI, view /results."""

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from sitewatch.results_model import ScoreReport
from sitewatch.sim import cli
from sitewatch.sim.footage import RunEntry
from sitewatch.sim.score import ScoreError, fetch_console
from tests.e2e.support import (
    NOW,
    OPERATOR_PASSWORD,
    OPERATOR_USER,
    Ingest,
    live_server,
)

MANIFEST = """
clips:
  - {file: yard.mp4, camera: con_yard, description: yard, licence: cc0, source_url: "https://x"}
  - {file: dock.mp4, camera: wh_dock, description: dock, licence: cc0, source_url: "https://x"}
"""
YARD = """
events:
  - {id: con-intruder-1, kind: real, description: intruder, start_s: 100, end_s: 130,
     expected: ALERT, alert_due_s: 105}
  - {id: con-cat-1, kind: noise, description: cat, start_s: 200, end_s: 210, expected: DISMISSED}
"""
DOCK = """
events:
  - {id: wh-forklift-1, kind: real, description: person, start_s: 20, end_s: 40,
     expected: ALERT, alert_due_s: 25}
"""


def _write_inputs(root: Path) -> tuple[Path, Path]:
    footage = root / "footage"
    (footage / "labels").mkdir(parents=True)
    (footage / "manifest.yaml").write_text(MANIFEST, encoding="utf-8")
    (footage / "labels" / "yard.yaml").write_text(YARD, encoding="utf-8")
    (footage / "labels" / "dock.yaml").write_text(DOCK, encoding="utf-8")
    start = NOW
    run = [
        RunEntry("yard.mp4", "con_yard", start),
        RunEntry("dock.mp4", "wh_dock", start),
    ]
    run_file = root / "run.json"
    run_file.write_text(json.dumps([e.to_json() for e in run]), encoding="utf-8")
    return footage / "manifest.yaml", run_file


def test_score_cli_against_live_console(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest, run_file = _write_inputs(tmp_path)
    results = tmp_path / "console" / "data" / "results"
    (tmp_path / "console").mkdir()
    with live_server(tmp_path / "console") as srv:
        ingest = Ingest(srv.url, srv.clock)
        try:
            srv.clock.advance(112)  # incident starts at +102 s, ALERT arrives at +112 s
            ingest.incident(
                "caught-1", site="construction-b", camera="con_yard", ago_s=10, duration_s=20
            )
            # A REVIEW where an ALERT was expected: the dock event is missed.
            ingest.incident(
                "rev-1", site="warehouse-a", camera="wh_dock", verdict="REVIEW", ago_s=92
            )
            # An ALERT at +317 s, far from every labelled event: the one false ALERT.
            srv.clock.advance(205)
            ingest.incident(
                "stray-1", site="construction-b", camera="con_yard", ago_s=5, duration_s=3
            )
            ingest.motion("construction-b", "con_yard", 4)
        finally:
            ingest.close()
        monkeypatch.setenv("SITEWATCH_OPERATOR_USER", OPERATOR_USER)
        monkeypatch.setenv("SITEWATCH_OPERATOR_PASSWORD", OPERATOR_PASSWORD)
        until = (NOW + timedelta(hours=2)).isoformat()
        code = cli.main(
            [
                "score",
                "--run", str(run_file),
                "--console", srv.url,
                "--manifest", str(manifest),
                "--results-dir", str(results),
                "--until", until,
            ]
        )  # fmt: skip
        assert code == 0
        (json_path,) = results.glob("score-*.json")
        (md_path,) = results.glob("score-*.md")
        report = ScoreReport.model_validate_json(json_path.read_text("utf-8"))
        assert report.caught == 1 and report.missed == ["wh-forklift-1"]
        assert report.real_events == 2 and report.clips == 2 and report.labelled_events == 3
        assert report.alerts == 2 and report.false_alerts == 1 and report.reviews == 1
        assert report.false_alert_ids == ["stray-1"]
        assert report.latency_max_s == pytest.approx(112 - 105)
        assert report.motion_triggers == 4
        assert report.targets["recall"].status == "insufficient_sample"
        md = md_path.read_text("utf-8")
        assert "wh-forklift-1" in md and "not field data" in md
        with httpx.Client(base_url=srv.url) as http:
            r = http.post("/login", data={"user": OPERATOR_USER, "password": OPERATOR_PASSWORD})
            assert r.status_code == 303
            page = http.get("/results")
        assert page.status_code == 200
        assert "Measured on 3 labelled events (2 real) in 2 clips" in page.text
        assert "con-intruder-1" in page.text and "wh-forklift-1" in page.text
        assert "Insufficient sample" in page.text


def test_score_cli_requires_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    manifest, run_file = _write_inputs(tmp_path)
    monkeypatch.delenv("SITEWATCH_OPERATOR_USER", raising=False)
    monkeypatch.delenv("SITEWATCH_OPERATOR_PASSWORD", raising=False)
    argv = ["score", "--run", str(run_file), "--console", "http://127.0.0.1:1"]
    assert cli.main([*argv, "--manifest", str(manifest)]) == 2


def test_score_cli_run_clip_without_labels_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, run_file = _write_inputs(tmp_path)
    run_file.write_text(
        json.dumps([RunEntry("other.mp4", "con_yard", NOW).to_json()]), encoding="utf-8"
    )
    monkeypatch.setenv("SITEWATCH_OPERATOR_USER", "u")
    monkeypatch.setenv("SITEWATCH_OPERATOR_PASSWORD", "p")
    argv = ["score", "--run", str(run_file), "--console", "http://127.0.0.1:1"]
    assert cli.main([*argv, "--manifest", str(manifest)]) == 2


def test_unreachable_console_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, run_file = _write_inputs(tmp_path)
    monkeypatch.setenv("SITEWATCH_OPERATOR_USER", "u")
    monkeypatch.setenv("SITEWATCH_OPERATOR_PASSWORD", "p")
    argv = ["score", "--run", str(run_file), "--console", "http://127.0.0.1:1"]
    assert cli.main([*argv, "--manifest", str(manifest)]) == 2


def _incident_row(n: int) -> dict[str, object]:
    return {
        "incident_id": f"i{n}",
        "camera": "con_yard",
        "verdict": "DISMISSED",
        "started_at": "2026-12-22T05:40:00+00:00",
        "ended_at": None,
        "first_alert_received_at": None,
        "clock_skew": False,
        "status": "open",
    }


def test_fetch_pages_through_all_incidents() -> None:
    total = 1203
    offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            return httpx.Response(303)
        if request.url.path == "/api/v1/incidents":
            off = int(request.url.params["offset"])
            offsets.append(off)
            assert "status" not in request.url.params
            return httpx.Response(
                200, json=[_incident_row(n) for n in range(off, min(off + 500, total))]
            )
        return httpx.Response(
            200,
            json={"motion_triggers": 9, "alerts": 0, "reviews": 0, "dismissed": 0, "motion_only": 0,
                  "by_site": {}},
        )  # fmt: skip

    incidents, noise = fetch_console(
        "http://console", "u", "p", NOW, NOW, transport=httpx.MockTransport(handler)
    )
    assert len(incidents) == total and offsets == [0, 500, 1000] and noise.motion_triggers == 9


def test_fetch_login_failure_does_not_leak_password() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    with pytest.raises(ScoreError) as exc:
        fetch_console(
            "http://console", "u", "s3cret-pw", NOW, NOW, transport=httpx.MockTransport(handler)
        )
    assert "s3cret-pw" not in str(exc.value)


def test_until_bounds_incidents_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            return httpx.Response(303)
        if request.url.path == "/api/v1/incidents":
            early, late = _incident_row(1), _incident_row(2)
            late["started_at"] = "2026-12-22T09:00:00+00:00"
            return httpx.Response(200, json=[early, late])
        return httpx.Response(
            200,
            json={"motion_triggers": 1, "alerts": 0, "reviews": 0, "dismissed": 0,
                  "motion_only": 0},
        )  # fmt: skip

    incidents, _ = fetch_console(
        "http://console", "u", "p", NOW, NOW + timedelta(hours=1),
        transport=httpx.MockTransport(handler),
    )  # fmt: skip
    assert [i.incident_id for i in incidents] == ["i1"]
