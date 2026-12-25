"""FastAPI application factory and server entrypoint."""

import asyncio
import logging
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from sitewatch.clock import Clock, SystemClock
from sitewatch.console.archive import ArchiveMover
from sitewatch.console.auth import ServiceAuthenticator, SiteAuthenticator
from sitewatch.console.db import Repository
from sitewatch.console.enricher_api import router as enricher_router
from sitewatch.console.events import EventBus
from sitewatch.console.ingest import router as ingest_router
from sitewatch.console.live import LiveStore
from sitewatch.console.live import ingest_router as live_ingest_router
from sitewatch.console.live import router as live_router
from sitewatch.console.login import router as login_router
from sitewatch.console.notify import Notifier
from sitewatch.console.operator_api import audit_json
from sitewatch.console.operator_api import router as operator_router
from sitewatch.console.session import CredentialChecker, LoginRateLimiter, SessionManager
from sitewatch.console.settings import ConsoleSettings, load_sites
from sitewatch.console.video import VideoRelay, VideoSlots
from sitewatch.console.video import router as video_router
from sitewatch.console.web import install_web
from sitewatch.logging_utils import setup_logging

_QUIET_PATHS = ("/api/v1/ingest/live/", "/api/v1/live/", "/api/v1/video/")


class LiveAccessFilter(logging.Filter):
    """Drops uvicorn access lines for the live picture endpoints (about 2 a second, all day).

    Only the access logger is filtered: warnings and errors from the app's own loggers stay.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            path = args[2]
            if isinstance(path, str) and path.startswith(_QUIET_PATHS):
                return False
        return True


def create_app(
    settings: ConsoleSettings,
    clock: Clock | None = None,
    notifier_factory: Callable[[Repository], Notifier] | None = None,
    video_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """`notifier_factory` lets tests swap the ntfy transport and timings; `video_transport` the
    go2rtc relay transport."""
    clock = clock if clock is not None else SystemClock()
    sessions = SessionManager(settings.session_secret, clock)  # fails fast on a weak secret
    settings.notify.validate()  # fails fast on an incomplete push config
    sites = load_sites(settings.sites_file) if settings.sites_file.exists() else []
    repo = Repository(
        settings.db_path, clock, site_timezones={s.site_id: s.timezone for s in sites}
    )
    repo.upsert_sites(sites)
    bus = EventBus()
    repo.set_audit_listener(lambda entry: bus.publish("audit", audit_json(entry)))
    if notifier_factory is not None:
        notifier = notifier_factory(repo)
    else:
        notifier = Notifier(settings.notify, repo, clock)

    video_relay = VideoRelay(video_transport)
    # Live windows per site (hours); a site not in sites.yaml gets DEFAULT_WINDOW_HOURS.
    archive = ArchiveMover(
        repo,
        settings.media_dir,
        settings.archive_dir,
        clock,
        {s.site_id: s.live_window_hours for s in sites},
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        bus.bind_loop(asyncio.get_running_loop())
        await notifier.start()
        await archive.start()
        try:
            yield
        finally:
            await archive.stop()
            await notifier.stop()
            await video_relay.close()

    app = FastAPI(title="Wardline Console", lifespan=lifespan)  # CORS intentionally off
    app.state.settings = settings
    app.state.clock = clock
    app.state.repo = repo
    app.state.bus = bus
    app.state.notifier = notifier
    app.state.media_dir = settings.media_dir
    app.state.archive_dir = settings.archive_dir
    app.state.archive = archive
    app.state.live = LiveStore(clock)
    app.state.video_audit = LiveStore(clock)  # live_video audit marks, apart from live_view
    app.state.video_slots = VideoSlots()
    app.state.video_relay = video_relay
    app.state.site_records = {s.site_id: s for s in sites}  # live windows (archive)
    app.state.authenticator = SiteAuthenticator({s.site_id: s.key_hash for s in sites})
    app.state.service_auth = ServiceAuthenticator(settings.enricher_key_hash)
    app.state.sessions = sessions
    app.state.login_limiter = LoginRateLimiter(clock)
    app.state.credentials = CredentialChecker(
        settings.operator_user, settings.operator_password_hash
    )
    app.include_router(ingest_router)
    app.include_router(live_ingest_router)
    app.include_router(login_router)
    app.include_router(operator_router)
    app.include_router(live_router)
    app.include_router(video_router)
    app.include_router(enricher_router)  # X-Service-Key only (optional AI enricher)
    install_web(app)  # pages, /static and security headers (CSP) on every response

    @app.exception_handler(RequestValidationError)
    async def _validation(_req: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not echo request input back (it may be binary and is never useful to agents).
        errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    return app


def main() -> None:
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    logging.getLogger("uvicorn.access").addFilter(LiveAccessFilter())
    app = create_app(ConsoleSettings.from_env())
    uvicorn.run(app, host=os.environ.get("SITEWATCH_BIND", "127.0.0.1"), port=8080)
