import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sitewatch.console import auth
from sitewatch.console.db import Repository
from tests.conftest import valid_incident_kwargs

IID = "inc-1"
SITE = "construction-b"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 100


def inc_json(**over: Any) -> dict[str, Any]:
    kw = valid_incident_kwargs(**{"incident_id": IID, "site_id": SITE, **over})
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in kw.items()}


def put(client: TestClient, hdr: Any, body: dict[str, Any], site: str = SITE, iid: str = IID):
    return client.put(f"/api/v1/ingest/incidents/{iid}", json=body, headers=hdr(site))


def test_upsert_requires_site_key(client: TestClient) -> None:
    assert client.put(f"/api/v1/ingest/incidents/{IID}", json=inc_json()).status_code == 401


@pytest.mark.parametrize("key", ["", "nodot", ".x", "x.", "unknown.secret", "construction-b.bad"])
def test_malformed_or_wrong_keys_401(client: TestClient, key: str) -> None:
    r = client.put(f"/api/v1/ingest/incidents/{IID}", json=inc_json(), headers={"X-Site-Key": key})
    assert r.status_code == 401


def test_site_with_empty_key_hash_cannot_authenticate(client: TestClient) -> None:
    r = client.post(
        "/api/v1/ingest/motion",
        json={"site_id": "care-d", "camera": "c", "trigger_times": []},
        headers={"X-Site-Key": "care-d."},
    )
    assert r.status_code == 401
    r = client.post(
        "/api/v1/ingest/motion",
        json={"site_id": "care-d", "camera": "c", "trigger_times": []},
        headers={"X-Site-Key": "care-d.anything"},
    )
    assert r.status_code == 401


def test_key_of_other_site_is_not_accepted_for_site_id_swap(client: TestClient, keys) -> None:
    secret = keys["retail-c"].split(".", 1)[1]
    r = client.put(
        f"/api/v1/ingest/incidents/{IID}",
        json=inc_json(),
        headers={"X-Site-Key": f"construction-b.{secret}"},
    )
    assert r.status_code == 401


def test_argon2_runs_once_per_key(client: TestClient, hdr, monkeypatch) -> None:
    authn = client.app.state.authenticator  # type: ignore[attr-defined]
    calls = 0
    real = authn._hasher

    class Counting:
        def verify(self, *a: Any, **k: Any) -> bool:
            nonlocal calls
            calls += 1
            return real.verify(*a, **k)

    monkeypatch.setattr(authn, "_hasher", Counting())
    for seq in (1, 2, 3):
        assert put(client, hdr, inc_json(seq=seq)).status_code == 200
    assert calls == 1


def test_cache_is_bounded(key_hashes: dict[str, str]) -> None:
    a = auth.SiteAuthenticator({"warehouse-a": key_hashes["warehouse-a"]})
    assert a.authenticate("warehouse-a.secret-warehouse-a") == "warehouse-a"
    for i in range(200):
        assert a.authenticate(f"warehouse-a.wrong{i}") is None
    assert len(a._cache) <= 64  # type: ignore[attr-defined]


def test_site_cannot_write_other_sites_incident(client: TestClient, hdr) -> None:
    r = put(client, hdr, inc_json(site_id="retail-c"))
    assert r.status_code == 403


def test_cannot_overwrite_incident_owned_by_other_site(client: TestClient, hdr) -> None:
    assert put(client, hdr, inc_json()).status_code == 200
    body = inc_json(site_id="retail-c", seq=5)
    assert put(client, hdr, body, site="retail-c").status_code == 403


def test_path_body_id_mismatch_422(client: TestClient, hdr) -> None:
    assert put(client, hdr, inc_json(), iid="other").status_code == 422


@pytest.mark.parametrize("bad", ["..", ".", "a b", "a%2Fb", "x" * 129])
def test_bad_incident_ids_422(client: TestClient, hdr, bad: str) -> None:
    r = client.put(
        f"/api/v1/ingest/incidents/{bad}/snapshot",
        content=JPEG,
        headers={**hdr(SITE), "Content-Type": "image/jpeg"},
    )
    assert r.status_code in (404, 422)
    r = client.put(
        f"/api/v1/ingest/incidents/{bad}",
        json={**inc_json(), "incident_id": bad},
        headers=hdr(SITE),
    )
    assert r.status_code in (404, 422)


def test_dotdot_snapshot_422(client: TestClient, hdr) -> None:
    # httpx normalises "/../" so hit the handler through a literal id
    r = client.put(
        "/api/v1/ingest/incidents/..%2f/snapshot",
        content=JPEG,
        headers={**hdr(SITE), "Content-Type": "image/jpeg"},
    )
    assert r.status_code in (404, 422)


def test_older_seq_ignored_and_verdict_never_lowered(
    client: TestClient, hdr, repo: Repository
) -> None:
    put(client, hdr, inc_json(seq=2, verdict="ALERT"))
    r = put(client, hdr, inc_json(seq=1, verdict="REVIEW"))
    stored = repo.get_incident(IID)
    assert stored is not None
    assert r.json() == {"applied": False} and stored.verdict == "ALERT"
    put(client, hdr, inc_json(seq=3, verdict="REVIEW"))
    stored = repo.get_incident(IID)
    assert stored is not None and stored.verdict == "ALERT"


def test_duplicate_delivery_is_idempotent(client: TestClient, hdr, repo: Repository) -> None:
    assert put(client, hdr, inc_json(seq=1)).json() == {"applied": True}
    assert put(client, hdr, inc_json(seq=1)).json() == {"applied": False}
    assert len(repo.list_incidents()) == 1


def test_first_alert_received_at_set_once(client: TestClient, hdr, repo: Repository, clock) -> None:
    put(client, hdr, inc_json(seq=1, verdict="REVIEW"))
    s = repo.get_incident(IID)
    assert s is not None and s.first_alert_received_at is None
    clock.advance(30)
    put(client, hdr, inc_json(seq=2, verdict="ALERT"))
    s = repo.get_incident(IID)
    assert s is not None and s.first_alert_received_at == datetime(
        2026, 12, 21, 23, 0, 30, tzinfo=UTC
    )
    clock.advance(30)
    put(client, hdr, inc_json(seq=3, verdict="ALERT"))
    s2 = repo.get_incident(IID)
    assert s2 is not None and s2.first_alert_received_at == s.first_alert_received_at
    assert s2.received_at > s.received_at


def test_status_transitions(client: TestClient, hdr, repo: Repository) -> None:
    put(client, hdr, inc_json(seq=1, verdict="DISMISSED"))
    s = repo.get_incident(IID)
    assert s is not None and s.status == "auto_closed"
    put(client, hdr, inc_json(seq=2, verdict="REVIEW"))
    s = repo.get_incident(IID)
    assert s is not None and s.status == "open"
    # new REVIEW incident starts open
    put(client, hdr, {**inc_json(), "incident_id": "i2", "verdict": "ALERT"}, iid="i2")
    s = repo.get_incident("i2")
    assert s is not None and s.status == "open"


def test_guard_status_not_overwritten(client: TestClient, hdr, repo: Repository) -> None:
    put(client, hdr, inc_json(seq=1, verdict="ALERT"))
    repo._conn.execute("UPDATE incidents SET status='acknowledged'")  # type: ignore[attr-defined]
    put(client, hdr, inc_json(seq=2, verdict="ALERT"))
    s = repo.get_incident(IID)
    assert s is not None and s.status == "acknowledged"


# ---- media -------------------------------------------------------------
def put_media(client: TestClient, hdr, kind: str, data: bytes, ctype: str | None = None, **kw):
    default = "image/jpeg" if kind == "snapshot" else "video/mp4"
    return client.put(
        f"/api/v1/ingest/incidents/{kw.get('iid', IID)}/{kind}",
        content=data,
        headers={**hdr(kw.get("site", SITE)), "Content-Type": ctype or default},
    )


def test_snapshot_rejects_non_jpeg_and_oversize(client: TestClient, hdr) -> None:
    assert put_media(client, hdr, "snapshot", b"GIF89a...").status_code == 415
    big = b"\xff\xd8\xff" + b"0" * (2 * 1024 * 1024)
    assert put_media(client, hdr, "snapshot", big).status_code == 413


def test_snapshot_wrong_content_type_415(client: TestClient, hdr) -> None:
    assert put_media(client, hdr, "snapshot", JPEG, ctype="image/png").status_code == 415
    assert (
        put_media(client, hdr, "snapshot", JPEG, ctype="image/jpeg; charset=x").status_code == 415
    )


def test_snapshot_stored_before_incident_and_replaced(
    client: TestClient, hdr, repo: Repository, settings
) -> None:
    assert put_media(client, hdr, "snapshot", JPEG).status_code == 200
    path = Path(settings.data_dir) / "media" / SITE / IID / "snapshot.jpg"
    assert path.read_bytes() == JPEG
    new = JPEG + b"zz"
    assert put_media(client, hdr, "snapshot", new).status_code == 200
    assert path.read_bytes() == new
    assert [p.name for p in path.parent.iterdir()] == ["snapshot.jpg"]
    m = repo.get_media(IID, "snapshot")
    assert m is not None and m.site_id == SITE and m.bytes == len(new)
    # incident arrives later, still fine; another site cannot touch it
    assert put(client, hdr, inc_json()).status_code == 200
    assert put_media(client, hdr, "snapshot", JPEG, site="retail-c").status_code == 403


def test_media_before_incident_other_site_forbidden(client: TestClient, hdr) -> None:
    assert put_media(client, hdr, "snapshot", JPEG).status_code == 200
    assert put_media(client, hdr, "clip", MP4, site="retail-c").status_code == 403
    assert put(client, hdr, inc_json(site_id="retail-c"), site="retail-c").status_code == 403


def test_clip_checks(client: TestClient, hdr, settings) -> None:
    assert put_media(client, hdr, "clip", b"\x00\x00\x00\x18xxxxmp42").status_code == 415
    assert put_media(client, hdr, "clip", MP4, ctype="image/jpeg").status_code == 415
    assert put_media(client, hdr, "clip", MP4).status_code == 200
    assert (Path(settings.data_dir) / "media" / SITE / IID / "clip.mp4").read_bytes() == MP4


def test_size_cap_enforced_while_streaming(client: TestClient, hdr) -> None:
    def gen():
        yield b"\xff\xd8\xff"
        for _ in range(3):
            yield b"0" * (1024 * 1024)

    r = client.put(
        f"/api/v1/ingest/incidents/{IID}/snapshot",
        content=gen(),  # chunked, no Content-Length
        headers={**hdr(SITE), "Content-Type": "image/jpeg"},
    )
    assert r.status_code == 413


def test_media_requires_key(client: TestClient) -> None:
    r = client.put(
        f"/api/v1/ingest/incidents/{IID}/snapshot",
        content=JPEG,
        headers={"Content-Type": "image/jpeg"},
    )
    assert r.status_code == 401


# ---- heartbeat / motion ------------------------------------------------
def test_heartbeat_stored_with_server_time(
    client: TestClient, hdr, repo: Repository, clock
) -> None:
    body = {
        "site_id": SITE,
        "sent_at": "2020-01-01T00:00:00+00:00",
        "cameras": {"front": "online"},
        "config_version": "v1",
        "config_error": None,
    }
    assert client.post("/api/v1/ingest/heartbeats", json=body, headers=hdr(SITE)).status_code == 200
    site = next(s for s in repo.list_sites() if s["site_id"] == SITE)
    assert site["last_heartbeat_at"] == clock.now()
    assert site["cameras"] == {"front": "online"} and site["config_version"] == "v1"
    bad = {**body, "site_id": "retail-c"}
    assert client.post("/api/v1/ingest/heartbeats", json=bad, headers=hdr(SITE)).status_code == 403


def test_heartbeat_reports_config_change(repo: Repository, clock) -> None:
    from sitewatch.contracts import Heartbeat

    repo.upsert_sites([])
    hb = Heartbeat(
        site_id="x", sent_at=clock.now(), cameras={}, config_version="v1", config_error=None
    )
    from sitewatch.console.settings import SiteRecord

    repo.upsert_sites([SiteRecord("x", "X", "retail", "UTC", "")])
    r1 = repo.record_heartbeat(hb, clock.now())
    assert r1.config_version_changed
    r2 = repo.record_heartbeat(hb, clock.now())
    assert not r2.config_version_changed and not r2.config_error_changed
    r3 = repo.record_heartbeat(hb.model_copy(update={"config_error": "boom"}), clock.now())
    assert r3.config_error_changed and r3.previous_config_error is None


def test_motion_dedupe_and_site_check(client: TestClient, hdr, repo: Repository) -> None:
    body = {
        "site_id": SITE,
        "camera": "front",
        "trigger_times": ["2026-12-21T23:00:00+00:00", "2026-12-21T23:00:05+00:00"],
    }
    r = client.post("/api/v1/ingest/motion", json=body, headers=hdr(SITE))
    assert r.json() == {"inserted": 2}
    r = client.post("/api/v1/ingest/motion", json=body, headers=hdr(SITE))
    assert r.json() == {"inserted": 0}
    n = repo._conn.execute("SELECT count(*) FROM motion_triggers").fetchone()[0]  # type: ignore
    assert n == 2
    assert (
        client.post(
            "/api/v1/ingest/motion", json={**body, "site_id": "retail-c"}, headers=hdr(SITE)
        ).status_code
        == 403
    )


def test_sites_upserted_on_startup(repo: Repository) -> None:
    assert [s["site_id"] for s in repo.list_sites()] == sorted(
        ["warehouse-a", "construction-b", "retail-c", "care-d"]
    )


def test_db_path_and_wal(settings, app) -> None:
    assert os.path.exists(settings.data_dir / "db" / "console.db")


def test_binary_body_to_json_route_is_4xx_not_500(client: TestClient, hdr) -> None:
    r = client.put(
        f"/api/v1/ingest/incidents/{IID}",
        content=b"\xff\xd8\xff\x00",
        headers={**hdr(SITE), "Content-Type": "application/json"},
    )
    assert r.status_code in (400, 422)


BAD_IDS = ["C:", "D:..", "a:b", "con", "NUL.txt", ".hidden", "lpt1", "Com9.mp4"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_unsafe_ids_422_on_every_route(client: TestClient, hdr, bad: str) -> None:
    from urllib.parse import quote

    q = quote(bad, safe="")
    body = {**inc_json(), "incident_id": bad}
    assert (
        client.put(f"/api/v1/ingest/incidents/{q}", json=body, headers=hdr(SITE)).status_code == 422
    )
    for kind, data, ct in (("snapshot", JPEG, "image/jpeg"), ("clip", MP4, "video/mp4")):
        r = client.put(
            f"/api/v1/ingest/incidents/{q}/{kind}",
            content=data,
            headers={**hdr(SITE), "Content-Type": ct},
        )
        assert r.status_code == 422


def test_uuid_id_still_works(client: TestClient, hdr) -> None:
    import uuid

    i = str(uuid.uuid4())
    body = {**inc_json(), "incident_id": i}
    assert put(client, hdr, body, iid=i).status_code == 200


def test_media_namespaced_by_site(client: TestClient, hdr, settings) -> None:
    assert put_media(client, hdr, "snapshot", JPEG).status_code == 200
    assert (settings.data_dir / "media" / SITE / IID / "snapshot.jpg").exists()


def test_store_media_rejects_escape(tmp_path: Path) -> None:
    from fastapi import HTTPException

    from sitewatch.console.media import store_media

    with pytest.raises(HTTPException):
        store_media(tmp_path, "s", "..", "x.jpg", b"x")


def test_repo_cross_site_claims_forbidden(client: TestClient, hdr, repo: Repository) -> None:
    from sitewatch.console.db import UpsertResult
    from sitewatch.contracts import IncidentUpsert

    def mk(site: str, seq: int) -> IncidentUpsert:
        return IncidentUpsert(**valid_incident_kwargs(incident_id="race", site_id=site, seq=seq))

    assert repo.upsert_incident(mk("retail-c", 1)) is UpsertResult.APPLIED
    assert repo.upsert_incident(mk("care-d", 9)) is UpsertResult.FORBIDDEN
    s = repo.get_incident("race")
    assert s is not None and s.site_id == "retail-c" and s.seq == 1
    # media claimed first blocks another site's incident
    assert repo.save_media("m1", "retail-c", "snapshot", "p", 1)
    assert not repo.save_media("m1", "care-d", "snapshot", "q", 2)
    inc = IncidentUpsert(**valid_incident_kwargs(incident_id="m1", site_id="care-d"))
    assert repo.upsert_incident(inc) is UpsertResult.FORBIDDEN
    m = repo.get_media("m1", "snapshot")
    assert m is not None and m.site_id == "retail-c" and m.path == "p"


# --- timestamp plausibility (R38/R39): clamp, flag, audit; never reject -----------------
# Console clock is START = 2026-12-21 23:00 UTC; window is [now - 30 days, now + 2 days].

NOW = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)
JUST_FUTURE = NOW + timedelta(days=2) - timedelta(minutes=1)
TOO_FUTURE = NOW + timedelta(days=2) + timedelta(minutes=1)
JUST_PAST = NOW - timedelta(days=30) + timedelta(minutes=1)
TOO_PAST = NOW - timedelta(days=30) - timedelta(minutes=1)
FIELDS = ["started_at", "updated_at", "ended_at", "condition_met_at"]


def _skew_audits(repo: Repository) -> list[dict[str, Any]]:
    return [a for a in repo.list_audit() if a["action"] == "clock skew corrected"]


@pytest.mark.parametrize("bad", [TOO_FUTURE, TOO_PAST, datetime(9999, 12, 31, 23, 30, tzinfo=UTC)])
@pytest.mark.parametrize("field", FIELDS)
def test_implausible_incident_time_is_clamped_flagged_and_audited(
    client: TestClient, hdr, repo: Repository, field: str, bad: datetime
) -> None:
    r = put(client, hdr, inc_json(**{field: bad}))
    assert r.status_code == 200 and r.json() == {"applied": True}  # never dropped
    stored = repo.get_incident(IID)
    assert stored is not None and stored.clock_skew is True
    assert getattr(stored, field) == NOW  # clamped to the receive time
    (audit,) = _skew_audits(repo)
    assert audit["actor"] == f"system:{SITE}" and audit["incident_id"] == IID
    assert audit["detail"] == {"fields": [field], "original": {field: bad.isoformat()}}


def test_times_at_the_edges_are_kept(client: TestClient, hdr, repo: Repository) -> None:
    body = inc_json(started_at=JUST_PAST, updated_at=JUST_FUTURE, ended_at=JUST_FUTURE)
    assert put(client, hdr, body).status_code == 200
    stored = repo.get_incident(IID)
    assert stored is not None and stored.clock_skew is False
    assert stored.started_at == JUST_PAST and stored.updated_at == JUST_FUTURE
    assert _skew_audits(repo) == []


def test_clock_skew_flag_is_sticky_and_seq_semantics_unchanged(
    client: TestClient, hdr, repo: Repository
) -> None:
    assert put(client, hdr, inc_json(seq=2, started_at=TOO_FUTURE)).json() == {"applied": True}
    # Duplicate delivery of the same seq: stale, no second audit.
    assert put(client, hdr, inc_json(seq=2, started_at=TOO_FUTURE)).json() == {"applied": False}
    # Older seq still ignored.
    assert put(client, hdr, inc_json(seq=1)).json() == {"applied": False}
    # A later sane update keeps the flag (times came from the same skewed clock).
    assert put(client, hdr, inc_json(seq=3)).json() == {"applied": True}
    stored = repo.get_incident(IID)
    assert stored is not None and stored.clock_skew is True and stored.seq == 3
    assert len(_skew_audits(repo)) == 1


def test_incident_json_carries_clock_skew(client: TestClient, hdr) -> None:
    put(client, hdr, inc_json(started_at=TOO_FUTURE, updated_at=TOO_FUTURE))
    assert client.post("/login", data={"user": "op", "password": "correct-horse"}).status_code
    item = client.get(f"/api/v1/incidents/{IID}").json()
    assert item["clock_skew"] is True and item["started_at"] == NOW.isoformat()
    queue = client.get("/api/v1/incidents?status=open").json()
    assert [i["incident_id"] for i in queue] == [IID]  # a skewed ALERT is still in the queue


def _motion(client: TestClient, hdr, *times: datetime):
    body = {"site_id": SITE, "camera": "yard", "trigger_times": [t.isoformat() for t in times]}
    return client.post("/api/v1/ingest/motion", json=body, headers=hdr(SITE))


def test_motion_batch_clamps_only_offending_times(
    client: TestClient, hdr, repo: Repository
) -> None:
    ok = NOW - timedelta(minutes=5)
    r = _motion(client, hdr, ok, TOO_FUTURE, JUST_PAST)
    assert r.status_code == 200 and r.json() == {"inserted": 3}
    stored = repo._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "SELECT at FROM motion_triggers ORDER BY at"
    ).fetchall()
    got = sorted(datetime.fromisoformat(row["at"]) for row in stored)
    assert got == sorted([ok, NOW, JUST_PAST])


def _heartbeat(client: TestClient, hdr, sent_at: datetime):
    body = {
        "site_id": SITE,
        "sent_at": sent_at.isoformat(),
        "cameras": {"yard": "online"},
        "config_version": "v1",
        "config_error": None,
    }
    return client.post("/api/v1/ingest/heartbeats", json=body, headers=hdr(SITE))


def _site(client: TestClient) -> dict[str, Any]:
    return next(s for s in client.get("/api/v1/sites").json() if s["site_id"] == SITE)


def test_heartbeat_clock_skew_flag_on_and_off(client: TestClient, hdr) -> None:
    client.post("/login", data={"user": "op", "password": "correct-horse"})
    assert _heartbeat(client, hdr, NOW + timedelta(minutes=7)).status_code == 200
    site = _site(client)
    assert site["online"] is True and site["clock_skew"] is True
    assert site["clock_skew_s"] == 420
    assert _heartbeat(client, hdr, NOW - timedelta(minutes=4)).status_code == 200
    site = _site(client)
    assert site["clock_skew"] is False and site["clock_skew_s"] == -240
    assert _heartbeat(client, hdr, TOO_PAST).status_code == 200  # never rejected
    assert _site(client)["clock_skew"] is True
