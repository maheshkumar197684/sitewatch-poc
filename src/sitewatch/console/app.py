"""FastAPI application factory and server entrypoint."""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from sitewatch.clock import Clock, SystemClock
from sitewatch.console.auth import SiteAuthenticator
from sitewatch.console.db import Repository
from sitewatch.console.events import EventBus
from sitewatch.console.ingest import router as ingest_router
from sitewatch.console.settings import ConsoleSettings, load_sites
from sitewatch.logging_utils import setup_logging


def create_app(settings: ConsoleSettings, clock: Clock | None = None) -> FastAPI:
    clock = clock if clock is not None else SystemClock()
    sites = load_sites(settings.sites_file) if settings.sites_file.exists() else []
    repo = Repository(settings.db_path, clock)
    repo.upsert_sites(sites)
    bus = EventBus()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        bus.bind_loop(asyncio.get_running_loop())
        yield

    app = FastAPI(title="SiteWatch Console", lifespan=lifespan)  # CORS intentionally off
    app.state.settings = settings
    app.state.clock = clock
    app.state.repo = repo
    app.state.bus = bus
    app.state.media_dir = settings.media_dir
    app.state.authenticator = SiteAuthenticator({s.site_id: s.key_hash for s in sites})
    app.include_router(ingest_router)

    @app.exception_handler(RequestValidationError)
    async def _validation(_req: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not echo request input back (it may be binary and is never useful to agents).
        errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    return app


def main() -> None:
    setup_logging("INFO")
    app = create_app(ConsoleSettings.from_env())
    uvicorn.run(app, host=os.environ.get("SITEWATCH_BIND", "127.0.0.1"), port=8080)
