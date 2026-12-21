"""Operator login/logout (urlencoded form; no multipart dependency needed)."""

from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from sitewatch.console.session import (
    COOKIE_NAME,
    SESSION_MAX_AGE,
    CredentialChecker,
    LoginRateLimiter,
    SessionManager,
    csrf_guard,
)

router = APIRouter(dependencies=[Depends(csrf_guard)])
_FORM_MAX = 4096


def _redirect(location: str) -> Response:
    return Response(status_code=303, headers={"Location": location})


@router.post("/login")
async def login(request: Request) -> Response:
    limiter: LoginRateLimiter = request.app.state.login_limiter
    ip = request.client.host if request.client else "unknown"
    if not limiter.try_acquire(ip):
        raise HTTPException(status_code=429, detail="too many failed attempts")
    ok = False
    try:
        raw = await request.body()
        form = parse_qs(raw[:_FORM_MAX].decode("utf-8", errors="replace"), keep_blank_values=True)
        user = form.get("user", [""])[0]
        password = form.get("password", [""])[0]
        checker: CredentialChecker = request.app.state.credentials
        ok = await run_in_threadpool(checker.check, user, password)
    finally:
        if ok:
            limiter.release(ip)
        else:
            limiter.record_failure(ip)
    if not ok:
        raise HTTPException(status_code=401, detail="invalid credentials")
    sessions: SessionManager = request.app.state.sessions
    response = _redirect("/")
    response.set_cookie(
        COOKIE_NAME,
        sessions.issue(user),
        max_age=int(SESSION_MAX_AGE.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )
    return response


@router.post("/logout")
def logout(request: Request) -> Response:
    sessions: SessionManager = request.app.state.sessions
    sessions.revoke(request.cookies.get(COOKIE_NAME))
    response = _redirect("/login")
    response.delete_cookie(
        COOKIE_NAME, path="/", httponly=True, samesite="strict",
        secure=request.url.scheme == "https",
    )  # fmt: skip
    return response
