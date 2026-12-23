"""/results renders the newest scoring report; bad files give an error state, never a 500."""

import os
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sitewatch.console.settings import ConsoleSettings
from sitewatch.results_model import EventResult, ScoreReport, TargetResult
from tests.console import test_operator_api as _api

authed = _api.authed


def make_report(**over: object) -> ScoreReport:
    base: dict[str, object] = {
        "generated_at": datetime(2026, 12, 22, 6, 0, tzinfo=UTC),
        "clips": 2,
        "labelled_events": 3,
        "real_events": 2,
        "caught": 1,
        "missed": ["ret-loiter-1"],
        "recall": 0.5,
        "alerts": 2,
        "reviews": 1,
        "false_alerts": 1,
        "false_alert_ids": ["fa-<b>1</b>"],
        "false_alert_notes": ["fa-<b>1</b> on noise n1: cat"],
        "duplicate_alerts": 3,
        "duplicate_alert_ids": ["dup-1", "dup-2", "dup-3"],
        "false_alert_rate": 0.5,
        "motion_triggers": 40,
        "reduction": 0.95,
        "to_check_reduction": 0.925,
        "latency_p50_s": 7.0,
        "latency_max_s": 7.0,
        "clock_skew_incident_ids": ["skewed-1"],
        "per_event": [
            EventResult(
                event_id="con-intruder-1",
                clip="a.mp4",
                camera="con_yard",
                description="<script>alert(1)</script>",
                expected="ALERT",
                caught=True,
                incident_id="inc-1",
                verdict="ALERT",
                latency_s=7.0,
            ),
            EventResult(
                event_id="ret-loiter-1",
                clip="b.mp4",
                camera="ret_entrance",
                description="loiterer",
                expected="ALERT",
                caught=False,
            ),
        ],
        "targets": {
            "recall": TargetResult(
                label="Staged real events caught (recall)",
                target=">= 95%",
                value="1 of 2",
                status="insufficient_sample",
            )
        },
        "sample_statement": (
            "Measured on 3 labelled events in 2 clips - test footage, not field data."
        ),
    }
    base.update(over)
    return ScoreReport.model_validate(base)


@pytest.fixture
def results_dir(authed: TestClient) -> Path:
    settings: ConsoleSettings = authed.app.state.settings  # type: ignore[attr-defined]
    d = settings.data_dir / "results"
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_report_is_rendered_and_escaped(authed: TestClient, results_dir: Path) -> None:
    (results_dir / "score-20261222T060000Z.json").write_text(
        make_report().model_dump_json(), encoding="utf-8"
    )
    r = authed.get("/results")
    assert r.status_code == 200
    assert "Measured on 3 labelled events in 2 clips" in r.text
    assert "fewer items to check than raw motion triggers" in r.text
    assert "92.5%" in r.text and "Insufficient sample" in r.text
    assert "Missed" in r.text and "TIMES APPROXIMATE" in r.text
    assert "skewed-1" in r.text
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "fa-<b>1</b>" not in r.text
    assert "on noise n1: cat" in r.text
    assert "Duplicate alerts" in r.text and "dup-2" in r.text
    assert "No scoring report yet" not in r.text


def test_scored_time_is_us_format(authed: TestClient, results_dir: Path) -> None:
    (results_dir / "score-20261222T060000Z.json").write_text(
        make_report().model_dump_json(), encoding="utf-8"
    )
    text = authed.get("/results").text
    assert "Scored 12/22/2026 6:00:00 AM UTC." in text
    assert "2026-12-22 06:00:00" not in text


def test_newest_report_wins(authed: TestClient, results_dir: Path) -> None:
    old = make_report(sample_statement="OLD report statement")
    new = make_report(sample_statement="NEW report statement")
    (results_dir / "score-20261221T060000Z.json").write_text(old.model_dump_json(), "utf-8")
    (results_dir / "score-20261222T060000Z.json").write_text(new.model_dump_json(), "utf-8")
    text = authed.get("/results").text
    assert "NEW report statement" in text and "OLD report statement" not in text


@pytest.mark.parametrize(
    "content", ["{not json", '{"hello": "world"}', "[]", "", '{"caught": "many"}']
)
def test_malformed_or_foreign_file_is_error_state(
    authed: TestClient, results_dir: Path, content: str
) -> None:
    (results_dir / "score-20261222T060000Z.json").write_text(content, encoding="utf-8")
    r = authed.get("/results")
    assert r.status_code == 200
    assert 'data-testid="results-error"' in r.text
    assert "hello" not in r.text


def test_oversized_file_is_error_state(authed: TestClient, results_dir: Path) -> None:
    (results_dir / "score-20261222T060000Z.json").write_text(" " * 1_100_000, "utf-8")
    assert 'data-testid="results-error"' in authed.get("/results").text


def test_symlinks_and_other_names_are_ignored(
    authed: TestClient, results_dir: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(make_report().model_dump_json(), encoding="utf-8")
    (results_dir / "score-20261222T060000Z.md").write_text("x", encoding="utf-8")
    (results_dir / "score-evil.json").write_text(outside.read_text("utf-8"), "utf-8")
    (results_dir / "run-20261222T060000Z.json").write_text("[]", encoding="utf-8")
    try:
        os.symlink(outside, results_dir / "score-20261223T060000Z.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    assert "No scoring report yet" in authed.get("/results").text


def test_empty_state_without_results_dir(authed: TestClient) -> None:
    assert "No scoring report yet" in authed.get("/results").text


def test_results_copy_is_customer_ready(authed: TestClient, results_dir: Path) -> None:
    (results_dir / "score-20261222T060000Z.json").write_text(
        make_report().model_dump_json(), encoding="utf-8"
    )
    text = authed.get("/results").text
    assert "the spec's metric" not in text
    assert "Reduction to ALERTs only: 95.0%." in text
    # False alerts is a quality figure, not an ALERT: its card carries no ALERT edge.
    card = re.search(r'<div class="stat ([^"]+)">\s*<span class="stat-label">False alerts', text)
    assert card and "stat-alert" not in card.group(1)
