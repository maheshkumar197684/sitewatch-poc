"""Server-rendered guard console pages, static assets and security headers.

Pages render the shell and any server-side data through Jinja2 with autoescaping on. The live
console (queue, sites, detail) is filled in by static/js/console.js from the operator API and
its SSE stream; that script builds DOM nodes with textContent only.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sitewatch.console.db import NoiseMetrics, Repository, StoredIncident
from sitewatch.console.operator_api import (
    FALSE_ALARM_REASONS,
    NOISE_DEFAULT_WINDOW,
    site_window_metrics,
    site_windows,
)
from sitewatch.console.results import load_latest_report
from sitewatch.console.session import COOKIE_NAME, SessionManager
from sitewatch.console.timefmt import us_date, us_time, us_time_parts
from sitewatch.contracts import Verdict

_HERE = Path(__file__).parent
TEMPLATES_DIR = _HERE / "templates"
STATIC_DIR = _HERE / "static"

CSP = "; ".join(
    [
        "default-src 'self'",
        "img-src 'self'",
        "media-src 'self'",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    ]
)
_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
]
AUDIT_FETCH_LIMIT = 500
DISMISSED_LIMIT = 60
MOTION_TRIGGER_DEFINITION = (
    "the camera's motion sensor switching on, counted at most once per 30\u00a0s per camera"
)

_env = Environment(
    loader=FileSystemLoader(TEMPLATES_DIR),
    autoescape=True,  # every template is HTML; never mark user data |safe
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
# Every displayed time and date goes through these (US format); see timefmt.py.
_filters: dict[str, Any] = _env.filters  # jinja2's stubs type the values as its own filters
_filters["us_time"] = us_time
_filters["us_date"] = us_date

router = APIRouter(include_in_schema=False)


class SecurityHeaders:
    """Pure ASGI middleware (safe with streaming/SSE responses) adding CSP and friends."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in _SECURITY_HEADERS if k not in present]
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


def install_web(app: FastAPI) -> None:
    app.add_middleware(SecurityHeaders)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(router)


# --- helpers -----------------------------------------------------------------------


def _operator(request: Request) -> str | None:
    sessions: SessionManager = request.app.state.sessions
    user = sessions.verify(request.cookies.get(COOKIE_NAME))
    return user if user is not None and user == request.app.state.settings.operator_user else None


def _redirect(location: str) -> Response:
    return Response(status_code=303, headers={"Location": location, "Cache-Control": "no-store"})


def _render(name: str, **context: Any) -> HTMLResponse:
    html = _env.get_template(name).render(**context)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


def local_time(value: datetime, tz: str | None) -> tuple[str, str]:
    """('11:42 PM', 'CST') in the site's zone, or the UTC time labelled UTC."""
    return us_time_parts(value, tz)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


@dataclass(frozen=True)
class Tonight:
    motion_triggers: int
    alerts: int
    reviews: int
    window_label: str  # the header's tooltip: which hours the counts cover


def _repo(request: Request) -> Repository:
    return request.app.state.repo


def _now(request: Request) -> datetime:
    return request.app.state.clock.now()


def _window(request: Request) -> tuple[datetime, datetime]:
    now = _now(request)
    return now - NOISE_DEFAULT_WINDOW, now


def header_window_label(windows: Iterable[int]) -> str:
    hours = sorted(set(windows))
    if len(hours) == 1:
        return f"Last {hours[0]} hours, all sites"
    if not hours:
        return "All sites"
    return f"Last {' or '.join(str(h) for h in hours)} hours (each site's live window), all sites"


def _base(request: Request, user: str, active: str) -> dict[str, Any]:
    repo = _repo(request)
    since, _until = _window(request)
    # The header counts each site over its own live window (12 or 24 h, from its package).
    windows = site_windows(request, repo)
    m = site_window_metrics(repo, windows, _now(request))
    recent = repo.query_incidents(since=since, limit=500)
    return {
        "user": user,
        "active": active,
        "tonight": Tonight(
            m.motion_triggers, m.alerts, m.reviews, header_window_label(windows.values())
        ),
        "demo_time": any(i.demo_time for i in recent),
        "push": bool(request.app.state.notifier.enabled),
        "plural": plural,
    }


def _site_names(repo: Repository) -> dict[str, dict[str, Any]]:
    return {s["site_id"]: s for s in repo.list_sites()}


# --- pages -------------------------------------------------------------------------


@router.get("/login")
def login_page(request: Request) -> Response:
    if _operator(request) is not None:
        return _redirect("/")
    return _render("login.html", support_contact=request.app.state.settings.support_contact)


@router.get("/")
def console_page(request: Request) -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    return _render(
        "console.html",
        **_base(request, user, "console"),
        reasons=FALSE_ALARM_REASONS,
        server_now=_now(request).astimezone(UTC).isoformat(),
    )


@router.get("/live")
def live_page(request: Request) -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    # One audit entry per page load: who looked at live cameras is recorded.
    _repo(request).add_audit(user, "live_view_opened")
    return _render("live.html", **_base(request, user, "live"))


@router.get("/video")
def video_page(request: Request) -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    # One audit entry per page load: who opened live video is recorded.
    _repo(request).add_audit(user, "live_video_opened")
    return _render("video.html", **_base(request, user, "video"))


@dataclass(frozen=True)
class SiteNoise:
    site_id: str
    name: str
    metrics: NoiseMetrics
    window: str = "–"  # the noise window in the site's own zone: "11:40 AM – 11:40 PM CST"


def window_label(since: datetime, until: datetime, tz: str | None) -> str:
    """'12/21/2026 5:40 PM – 12/22/2026 5:40 AM UTC'; the end date only when it differs."""
    start, _ = us_time_parts(since, tz)
    end, zone = us_time_parts(until, tz)
    d0, d1 = us_date(since, tz), us_date(until, tz)
    return f"{d0} {start} – {end if d0 == d1 else f'{d1} {end}'} {zone}"


def clock_window(since: datetime, until: datetime, tz: str | None) -> str:
    """'11:40 AM – 11:40 PM CST': the window as times of day in one zone."""
    start, _ = us_time_parts(since, tz)
    end, zone = us_time_parts(until, tz)
    return f"{start} – {end} {zone}"


@dataclass(frozen=True)
class DismissedView:
    incident_id: str
    site_name: str
    camera: str
    time: str
    tz: str
    reasons: list[str]
    labels: list[str]
    top_score: float
    has_snapshot: bool
    # Archived: no thumbnail here, since fetching archived media writes "archive viewed" and a
    # page listing is not an opening (the card and its counts stay).
    archived: bool = False


def _dismissed_views(
    repo: Repository, rows: Iterable[StoredIncident], sites: dict[str, dict[str, Any]]
) -> list[DismissedView]:
    rows = list(rows)
    kinds = repo.media_kinds([r.incident_id for r in rows])
    out: list[DismissedView] = []
    for r in rows:
        site = sites.get(r.site_id, {})
        hhmm, tz = local_time(r.started_at, site.get("timezone"))
        out.append(
            DismissedView(
                incident_id=r.incident_id,
                site_name=str(site.get("name", r.site_id)),
                camera=r.camera,
                time=hhmm,
                tz=tz,
                reasons=r.reasons,
                labels=r.labels,
                top_score=r.top_score,
                has_snapshot="snapshot" in kinds.get(r.incident_id, set()),
                archived=r.archived_at is not None,
            )
        )
    return out


@router.get("/noise")
def noise_page(request: Request) -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    repo = _repo(request)
    since, until = _window(request)
    total = repo.noise_metrics(None, since, until)
    sites = _site_names(repo)
    per_site = [
        SiteNoise(
            sid,
            str(s["name"]),
            total.by_site.get(sid, NoiseMetrics()),
            clock_window(since, until, s.get("timezone")),
        )
        for sid, s in sites.items()
    ]
    for sid, m in total.by_site.items():
        if sid not in sites:
            per_site.append(SiteNoise(sid, sid, m))
    dismissed = repo.query_incidents(
        verdicts=[Verdict.DISMISSED], since=since, limit=DISMISSED_LIMIT
    )
    # Honest figure: everything a guard has to look at (ALERT + REVIEW) vs the motion triggers
    # a motion-alarm NVR would have raised in the same window.
    to_check = total.alerts + total.reviews
    reduction = (
        None
        if total.motion_triggers == 0
        else max(0.0, 100.0 * (1 - to_check / total.motion_triggers))
    )
    return _render(
        "noise.html",
        **_base(request, user, "noise"),
        total=total,
        per_site=per_site,
        dismissed=_dismissed_views(repo, dismissed, sites),
        reduction=reduction,
        definition=MOTION_TRIGGER_DEFINITION,
        window=window_label(since, until, None),
    )


@router.get("/results")
def results_page(request: Request) -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    state = load_latest_report(request.app.state.settings.data_dir / "results")
    return _render(
        "results.html",
        **_base(request, user, "results"),
        state=state,
        pct=_pct,
        secs=_secs,
    )


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _secs(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"


@dataclass(frozen=True)
class AuditView:
    id: int
    date: str
    time: str
    tz: str
    actor: str
    is_guard: bool
    action: str
    kind: str
    incident_id: str | None
    detail: list[tuple[str, str]]


def _detail_pairs(detail: dict[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for k, v in detail.items():
        if v is None or v == "":
            continue
        out.append((k.replace("_", " "), str(v)))
    return out


GUARD_ACTIONS = ("acknowledge", "escalate", "false_alarm")
_ACTION_KIND = {
    "acknowledge": "ack",
    "escalate": "escalate",
    "false_alarm": "false",
    "incident created": "created",
    "verdict raised": "raised",
    "incident reopened": "reopened",
    "rules updated": "config",
    "config error": "error",
    "config error cleared": "config",
}


@router.get("/audit")
def audit_page(request: Request, action: str = "", actor: str = "", incident: str = "") -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    repo = _repo(request)
    # Filters run in SQL so a busy action (live views) cannot push older rows out of the window.
    entries = repo.list_audit(
        AUDIT_FETCH_LIMIT, action=action, actor=actor.strip(), incident=incident.strip()
    )
    actions = sorted(set(repo.audit_actions()) | set(GUARD_ACTIONS))
    rows: list[AuditView] = []
    for e in entries:
        # Audit rows span sites, so they are shown in UTC (labelled), in the US format.
        at: datetime = e["at"].astimezone(UTC)
        clock, zone = us_time_parts(at, None, seconds=True)
        rows.append(
            AuditView(
                id=int(e["id"]),
                date=us_date(at),
                time=clock,
                tz=zone,
                actor=str(e["actor"]),
                is_guard=not str(e["actor"]).startswith("system:"),
                action=str(e["action"]),
                kind=_ACTION_KIND.get(str(e["action"]), "other"),
                incident_id=e["incident_id"],
                detail=_detail_pairs(e["detail"]),
            )
        )
    return _render(
        "audit.html",
        **_base(request, user, "audit"),
        rows=rows,
        actions=actions,
        f_action=action,
        f_actor=actor,
        f_incident=incident,
        fetched=len(entries),
        fetch_limit=AUDIT_FETCH_LIMIT,
    )


@router.get("/next-phase")
def next_phase_page(request: Request) -> Response:
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    return _render("next_phase.html", **_base(request, user, "next"))


@router.get("/archive")
def archive_page(request: Request) -> Response:
    """The Archive: a calendar of handled incidents past their live window (filled by
    static/js/archive.js, which reads ?day=YYYY-MM-DD&site=<id>&incident=<id>&view=)."""
    user = _operator(request)
    if user is None:
        return _redirect("/login")
    return _render("archive.html", **_base(request, user, "archive"))
