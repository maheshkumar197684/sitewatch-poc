"""Service-key routes for the optional AI enricher (Task 14).

The enricher authenticates with `X-Service-Key` (argon2 hash in SITEWATCH_ENRICHER_KEY_HASH),
never with the operator login, and can do exactly four things: list incidents waiting for a
description, count an attempt, read such an incident's snapshot, and add a description once.
Operator routes refuse the service key, and these routes refuse an operator session.
"""

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from sitewatch.clock import Clock
from sitewatch.console.auth import require_service
from sitewatch.console.db import Outcome, Repository
from sitewatch.console.events import EventBus
from sitewatch.console.media import validate_incident_id
from sitewatch.console.operator_api import media_response
from sitewatch.text_utils import DESCRIPTION_MAX, clean_text

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_service)])
Service = Annotated[str, Depends(require_service)]

MAX_ATTEMPTS = 3  # per incident, counted here so it survives enricher restarts


def _repo(request: Request) -> Repository:
    return request.app.state.repo


@router.get("/enricher/pending")
def pending(
    request: Request, limit: Annotated[int, Query(ge=1, le=50)] = 10
) -> list[dict[str, Any]]:
    """REVIEW/ALERT incidents with a snapshot, no description and attempts left, received in
    the last ENRICH_MAX_AGE_H hours; ALERT first, then newest (R44). Minimal fields: no site,
    camera, reasons or labels."""
    clock: Clock = request.app.state.clock
    max_age = timedelta(hours=request.app.state.settings.enrich_max_age_h)
    return _repo(request).enrichment_pending(limit, MAX_ATTEMPTS, clock.now() - max_age)


@router.post("/enricher/incidents/{incident_id}/attempt")
def claim_attempt(incident_id: str, request: Request) -> dict[str, int]:
    validate_incident_id(incident_id)
    outcome, attempt = _repo(request).claim_enrichment_attempt(incident_id, MAX_ATTEMPTS)
    if outcome is Outcome.NOT_FOUND:
        raise HTTPException(status_code=404, detail="incident not found")
    if outcome is Outcome.CONFLICT:
        raise HTTPException(status_code=409, detail="incident not eligible or out of attempts")
    return {"attempt": attempt}


@router.get("/enricher/incidents/{incident_id}/snapshot")
def snapshot(incident_id: str, request: Request) -> FileResponse:
    """Only snapshots of incidents still waiting for a description (REVIEW/ALERT, none set):
    the service key cannot read DISMISSED or already-described media."""
    validate_incident_id(incident_id)
    if not _repo(request).is_enrichable(incident_id):
        raise HTTPException(status_code=404, detail="media not found")
    return media_response(request, incident_id, "snapshot", "image/jpeg")


class DescriptionBody(BaseModel):
    text: str = Field(min_length=1, max_length=DESCRIPTION_MAX)
    model: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._:/@+-]+$")


@router.put("/incidents/{incident_id}/description")
def put_description(
    incident_id: str, body: DescriptionBody, request: Request, actor: Service
) -> dict[str, Any]:
    validate_incident_id(incident_id)
    text = clean_text(body.text)
    if not text:
        raise HTTPException(status_code=422, detail="description is empty")
    repo = _repo(request)
    outcome = repo.set_description(incident_id, text, body.model, actor)
    if outcome is Outcome.NOT_FOUND:
        raise HTTPException(status_code=404, detail="incident not found")
    if outcome is Outcome.CONFLICT:
        raise HTTPException(status_code=409, detail="description already set or not eligible")
    inc = repo.get_incident(incident_id)
    assert inc is not None
    bus: EventBus = request.app.state.bus
    bus.publish(
        "incident",
        {
            "incident_id": incident_id,
            "site_id": inc.site_id,
            "verdict": inc.verdict.value,
            "status": inc.status,
        },
    )
    return {"incident_id": incident_id, "description": text}
