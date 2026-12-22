"""Service-key routes for the optional AI enricher (Task 14)."""

from dataclasses import replace
from typing import Any

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sitewatch.console.app import create_app
from sitewatch.console.db import Repository
from sitewatch.console.settings import ConsoleSettings
from tests.conftest import FakeClock
from tests.console.test_operator_api import JPEG, Ingest, login

ENRICHER_KEY = "enricher-test-key-0123456789"


@pytest.fixture(scope="session")
def enricher_hash() -> str:
    return PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(ENRICHER_KEY)


@pytest.fixture
def app(settings: ConsoleSettings, clock: FakeClock, enricher_hash: str) -> FastAPI:
    return create_app(replace(settings, enricher_key_hash=enricher_hash), clock)


@pytest.fixture
def svc() -> dict[str, str]:
    return {"X-Service-Key": ENRICHER_KEY}


@pytest.fixture
def ingest(client: TestClient, hdr: Any) -> Ingest:
    return Ingest(client, hdr)


def seed(ingest: Ingest, iid: str, verdict: str = "ALERT", snapshot: bool = True, **kw: Any):
    ingest.incident(iid, verdict=verdict, **kw)
    if snapshot:
        ingest.media(iid, "snapshot")


def put_desc(client: TestClient, iid: str, headers: dict[str, str], text: str = "A person."):
    return client.put(
        f"/api/v1/incidents/{iid}/description",
        json={"text": text, "model": "qwen3-vl:2b-instruct"},
        headers=headers,
    )


def test_description_requires_service_key(
    client: TestClient, ingest: Ingest, svc: dict[str, str], repo: Repository
) -> None:
    seed(ingest, "inc-1")
    assert put_desc(client, "inc-1", {}).status_code == 401
    assert put_desc(client, "inc-1", {"X-Service-Key": "wrong"}).status_code == 401
    assert repo.get_incident("inc-1").description is None  # type: ignore[union-attr]
    r = put_desc(client, "inc-1", svc, "One person walks along the fence.")
    assert r.status_code == 200
    assert repo.get_incident("inc-1").description == "One person walks along the fence."  # type: ignore[union-attr]
    audit = repo.list_audit()
    entry = next(e for e in audit if e["action"] == "ai description added")
    assert entry["incident_id"] == "inc-1" and entry["actor"] == "service:enricher"
    assert entry["detail"]["model"] == "qwen3-vl:2b-instruct"


def test_description_publishes_incident_event(
    app: FastAPI, client: TestClient, ingest: Ingest, svc: dict[str, str]
) -> None:
    seed(ingest, "inc-1")
    published: list[tuple[str, dict[str, Any]]] = []
    app.state.bus.publish = lambda kind, data: published.append((kind, data))  # type: ignore[method-assign]
    assert put_desc(client, "inc-1", svc).status_code == 200
    assert (
        "incident",
        {"incident_id": "inc-1", "site_id": "warehouse-a", "verdict": "ALERT", "status": "open"},
    ) in published


def test_second_description_is_409(
    client: TestClient, ingest: Ingest, svc: dict[str, str], repo: Repository
) -> None:
    seed(ingest, "inc-1")
    assert put_desc(client, "inc-1", svc, "first").status_code == 200
    assert put_desc(client, "inc-1", svc, "second").status_code == 409
    assert repo.get_incident("inc-1").description == "first"  # type: ignore[union-attr]


def test_description_validation(
    client: TestClient, ingest: Ingest, svc: dict[str, str], repo: Repository
) -> None:
    seed(ingest, "inc-1")
    assert put_desc(client, "bad id!", svc).status_code in (404, 422)
    assert put_desc(client, "CON", svc).status_code == 422
    assert put_desc(client, "missing-1", svc).status_code == 404
    assert put_desc(client, "inc-1", svc, "x" * 1001).status_code == 422
    assert put_desc(client, "inc-1", svc, " \x00\x07 ").status_code == 422
    r = put_desc(client, "inc-1", svc, "Line one.\nLine\x00 two.\x1b[31m\u0085")
    assert r.status_code == 200
    assert repo.get_incident("inc-1").description == "Line one. Line two.[31m"  # type: ignore[union-attr]


def test_description_refused_for_dismissed(
    client: TestClient, ingest: Ingest, svc: dict[str, str]
) -> None:
    seed(ingest, "inc-d", verdict="DISMISSED")
    assert put_desc(client, "inc-d", svc).status_code == 409


def test_operator_session_cannot_write_description(app: FastAPI, ingest: Ingest) -> None:
    seed(ingest, "inc-1")
    op = TestClient(app)
    assert login(op).status_code == 303
    assert put_desc(op, "inc-1", {}).status_code == 401
    assert op.get("/api/v1/enricher/pending").status_code == 401


def test_service_key_cannot_call_operator_routes(client: TestClient, svc: dict[str, str]) -> None:
    for path in ("/api/v1/incidents", "/api/v1/sites", "/api/v1/audit", "/api/v1/stream"):
        assert client.get(path, headers=svc).status_code == 401, path
    r = client.post("/api/v1/incidents/inc-1/actions", json={"action": "acknowledge"}, headers=svc)
    assert r.status_code in (401, 403)


def test_no_hash_configured_refuses_every_key(settings: ConsoleSettings, clock: FakeClock) -> None:
    c = TestClient(create_app(settings, clock))
    assert c.get("/api/v1/enricher/pending", headers={"X-Service-Key": ""}).status_code == 401
    assert c.get("/api/v1/enricher/pending", headers={"X-Service-Key": "x"}).status_code == 401


def test_pending_lists_only_eligible_oldest_first(
    client: TestClient, ingest: Ingest, svc: dict[str, str], clock: FakeClock
) -> None:
    seed(ingest, "new-alert", verdict="ALERT", seq=1)
    seed(ingest, "old-review", verdict="REVIEW", seq=2, camera="back")
    seed(ingest, "dismissed", verdict="DISMISSED", seq=3, camera="gate")
    seed(ingest, "no-snap", verdict="ALERT", snapshot=False, seq=4, camera="yard")
    seed(ingest, "described", verdict="ALERT", seq=5, camera="dock")
    assert put_desc(client, "described", svc).status_code == 200
    # make old-review the oldest
    client.app.state.repo._conn.execute(  # type: ignore[attr-defined]
        "UPDATE incidents SET started_at='2026-12-21T22:00:00+00:00' WHERE incident_id=?",
        ("old-review",),
    )
    r = client.get("/api/v1/enricher/pending", headers=svc)
    assert r.status_code == 200
    rows = r.json()
    assert [x["incident_id"] for x in rows] == ["old-review", "new-alert"]
    assert set(rows[0]) == {"incident_id", "verdict", "started_at", "attempts"}


def test_attempts_are_capped_and_pending_excludes_exhausted(
    client: TestClient, ingest: Ingest, svc: dict[str, str]
) -> None:
    seed(ingest, "inc-1")
    for n in (1, 2, 3):
        r = client.post("/api/v1/enricher/incidents/inc-1/attempt", headers=svc)
        assert r.status_code == 200 and r.json() == {"attempt": n}
    assert client.post("/api/v1/enricher/incidents/inc-1/attempt", headers=svc).status_code == 409
    assert client.get("/api/v1/enricher/pending", headers=svc).json() == []
    assert client.post("/api/v1/enricher/incidents/nope/attempt", headers=svc).status_code == 404
    assert client.post("/api/v1/enricher/incidents/inc-1/attempt").status_code == 401


def test_enricher_snapshot(client: TestClient, ingest: Ingest, svc: dict[str, str]) -> None:
    seed(ingest, "inc-1")
    seed(ingest, "no-snap", snapshot=False, seq=2, camera="yard")
    seed(ingest, "dismissed", verdict="DISMISSED", seq=3, camera="gate")
    r = client.get("/api/v1/enricher/incidents/inc-1/snapshot", headers=svc)
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg"
    assert client.get("/api/v1/enricher/incidents/inc-1/snapshot").status_code == 401
    assert client.get("/api/v1/enricher/incidents/no-snap/snapshot", headers=svc).status_code == 404
    assert (
        client.get("/api/v1/enricher/incidents/dismissed/snapshot", headers=svc).status_code == 404
    )
    assert client.get("/api/v1/enricher/incidents/CON/snapshot", headers=svc).status_code == 422
