from datetime import UTC, datetime, timedelta

from sitewatch.console.db import Repository
from sitewatch.contracts import IncidentUpsert, MotionTriggerBatch
from tests.conftest import FakeClock, valid_incident_kwargs

D = datetime(2026, 12, 21, tzinfo=UTC)
SINCE, UNTIL = D + timedelta(hours=22), D + timedelta(hours=24)


def t(hms: str) -> datetime:
    h, m, s = (int(x) for x in hms.split(":"))
    return D + timedelta(hours=h, minutes=m, seconds=s)


def seed(repo: Repository, motion_at: list[str], incidents: list[tuple[str, str]]) -> None:
    repo.add_motion(
        MotionTriggerBatch(site_id="s", camera="c", trigger_times=[t(x) for x in motion_at])
    )
    for i, (at, verdict) in enumerate(incidents):
        repo.upsert_incident(
            IncidentUpsert(
                **valid_incident_kwargs(
                    incident_id=f"i{i}",
                    site_id="s",
                    camera="c",
                    verdict=verdict,
                    started_at=t(at),
                    updated_at=t(at),
                )
            ),
            t(at),
        )


def make_repo() -> Repository:
    return Repository(":memory:", FakeClock(D))


def test_noise_metrics_counts_motion_only() -> None:
    repo = make_repo()
    seed(repo, motion_at=["23:00:00", "23:05:00"], incidents=[("23:05:03", "ALERT")])
    m = repo.noise_metrics(None, SINCE, UNTIL)
    assert (m.motion_triggers, m.alerts, m.motion_only) == (2, 1, 1)
    assert m.by_site["s"].motion_only == 1


def test_noise_metrics_range_site_and_verdicts() -> None:
    repo = make_repo()
    seed(
        repo,
        motion_at=["21:59:59", "23:00:00"],
        incidents=[("23:00:20", "REVIEW"), ("23:10:00", "DISMISSED"), ("21:00:00", "ALERT")],
    )
    m = repo.noise_metrics(None, SINCE, UNTIL)
    assert (m.motion_triggers, m.alerts, m.reviews, m.dismissed, m.motion_only) == (1, 0, 1, 1, 1)
    one = repo.noise_metrics("s", SINCE, UNTIL)
    assert one.by_site == {} and one.reviews == 1
    assert repo.noise_metrics("other", SINCE, UNTIL).motion_triggers == 0


def test_motion_near_incident_just_outside_range_counts_as_not_motion_only() -> None:
    repo = make_repo()
    seed(repo, motion_at=["22:00:03"], incidents=[("21:59:58", "ALERT")])
    m = repo.noise_metrics(None, SINCE, UNTIL)
    assert m.motion_triggers == 1 and m.motion_only == 0 and m.alerts == 0


def test_old_database_gets_clock_skew_columns(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE sites (site_id TEXT PRIMARY KEY, name TEXT NOT NULL, site_type TEXT NOT NULL,"
        " timezone TEXT NOT NULL, last_heartbeat_at TEXT, cameras_json TEXT, config_version TEXT,"
        " config_error TEXT);"
        "CREATE TABLE incidents (incident_id TEXT PRIMARY KEY, site_id TEXT NOT NULL,"
        " camera TEXT NOT NULL, seq INTEGER NOT NULL, verdict TEXT NOT NULL,"
        " priority TEXT NOT NULL, labels_json TEXT NOT NULL, top_score REAL NOT NULL,"
        " rule_ids_json TEXT NOT NULL, reasons_json TEXT NOT NULL,"
        " frigate_event_ids_json TEXT NOT NULL, started_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL, ended_at TEXT, condition_met_at TEXT,"
        " received_at TEXT NOT NULL, first_alert_received_at TEXT, demo_time INTEGER NOT NULL,"
        " status TEXT NOT NULL, description TEXT);"
    )
    conn.close()
    repo = Repository(path, FakeClock(datetime(2026, 12, 21, 23, 0, tzinfo=UTC)))
    cols = {r["name"] for r in repo._conn.execute("PRAGMA table_info(incidents)")}  # pyright: ignore[reportPrivateUsage]
    site_cols = {r["name"] for r in repo._conn.execute("PRAGMA table_info(sites)")}  # pyright: ignore[reportPrivateUsage]
    assert "clock_skew" in cols and "clock_skew_s" in site_cols
    assert "enrich_attempts" in cols
    repo.close()


def test_claim_push_only_for_the_upsert_that_first_stored_alert(repo: Repository) -> None:
    t0 = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 21, 23, 0, 5, tzinfo=UTC)
    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(verdict="REVIEW")), t0)
    assert repo.claim_push("inc-1", t0) is False  # not ALERT
    repo.upsert_incident(IncidentUpsert(**valid_incident_kwargs(verdict="ALERT", seq=2)), t1)
    assert repo.claim_push("inc-1", t0) is False  # not the upsert that raised it
    assert repo.claim_push("inc-1", t1) is True
    assert repo.claim_push("inc-1", t1) is False  # once only
    assert repo.claim_push("missing", t1) is False
