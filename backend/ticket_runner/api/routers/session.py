"""The session: who is signed in, the CSRF token, the break-glass password login, and logout."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from ..deps import ApiError, Db, csrf_token, ok, require_csrf, same, session_user
from ..forms import read_body, text
from ...version import app_version

router = APIRouter(prefix="/api/session", tags=["session"])


def session_state(db: sqlite3.Connection, request: Request) -> dict:
    from ...services.members import user_memberships
    from ...services.users import github_enabled, password_login, user_out

    try:
        user = session_user(db, request)
    except ApiError:
        user = None
    github = github_enabled()
    password = password_login() is not None
    return {
        "signed_in": user is not None,
        "csrf": csrf_token(request.session),
        "configured": github or password,
        "github_enabled": github,
        "password_enabled": password,
        "user": user_out(user) if user else None,
        "memberships": user_memberships(db, int(user["id"])) if user else [],
        "version": app_version(),
    }


def start_user_session(request: Request, user_id: int) -> None:
    """A new session (session_regenerate_id) for this user, with a new CSRF token."""
    request.session.clear()
    request.session["user_id"] = user_id
    if hasattr(request.state, "user"):
        del request.state.user  # session_user() looks the new user up again


@router.get("")
def session_get(request: Request, db: sqlite3.Connection = Db):
    return ok(session_state(db, request))


@router.post("/login", dependencies=[Depends(require_csrf)])
async def login(request: Request, db: sqlite3.Connection = Db):
    """The break-glass login: APP_USERNAME / APP_PASSWORD, only when both are set. Signs in as a local admin."""
    from ...services.users import local_admin_user, password_login

    login_pair = password_login()
    if login_pair is None:
        raise ApiError(404, "The password login is off. Sign in with GitHub.")
    username, password = login_pair
    body, _ = await read_body(request)
    # Both compares always run, so the time does not tell which one failed.
    user_ok = same(username, text(body, "username"))
    pass_ok = same(password, text(body, "password"))
    if not (user_ok and pass_ok):
        raise ApiError(401, "Invalid login.")
    user = local_admin_user(db, username)
    start_user_session(request, int(user["id"]))
    return ok(session_state(db, request))


@router.post("/logout", dependencies=[Depends(require_csrf)])
def logout(request: Request, db: sqlite3.Connection = Db):
    request.session.clear()
    request.state.user = None
    return ok(session_state(db, request))
