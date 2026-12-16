"""Login, logout and the CSRF token (the login form and the logout action of index.php)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ...config import env_value
from ..deps import ApiError, configured_username, csrf_token, ok, require_csrf, same, signed_in
from ..forms import read_body, text

router = APIRouter(prefix="/api/session", tags=["session"])


def _state(request: Request) -> dict:
    session = request.session
    state = {"signed_in": signed_in(session), "csrf": csrf_token(session), "configured": configured_username() is not None}
    if state["signed_in"]:
        state["username"] = session["user"]
    return state


@router.get("")
def session_state(request: Request):
    return ok(_state(request))


@router.post("/login", dependencies=[Depends(require_csrf)])
async def login(request: Request):
    body, _ = await read_body(request)
    try:
        username = env_value("APP_USERNAME")
        password = env_value("APP_PASSWORD")
    except RuntimeError:
        raise ApiError(500, "This app is not configured. Copy .env.example to .env and set the login.") from None
    # Both compares always run, so the time does not tell which one failed.
    user_ok = same(username, text(body, "username"))
    pass_ok = same(password, text(body, "password"))
    if not (user_ok and pass_ok):
        raise ApiError(401, "Invalid login.")
    # A new session (session_regenerate_id) with a new CSRF token. The chosen project is kept.
    project_id = request.session.get("project_id")
    request.session.clear()
    request.session["user"] = username
    if project_id is not None:
        request.session["project_id"] = project_id
    return ok(_state(request))


@router.post("/logout", dependencies=[Depends(require_csrf)])
def logout(request: Request):
    request.session.clear()
    return ok(_state(request))
