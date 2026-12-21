"""GitHub OAuth web sign-in. Scope read:user: it proves who you are and grants no repository access.

The browser goes to /api/auth/github/start, then to GitHub, then back to /api/auth/github/callback, which
signs the user in and redirects to `next` (a path on this site only). Errors go back to /login?error=...
"""

from __future__ import annotations

import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ...db import Connection
from ..deps import ApiError, Db
from ..openapi import PUBLIC, PUBLIC_OP, describe
from .session import start_user_session

router = APIRouter(prefix="/api/auth", tags=["auth"])

STATE_KEY = "oauth_state"
NEXT_KEY = "oauth_next"


def safe_next(value: str) -> str:
    """A same-origin path, else "/". No scheme, no host, no protocol-relative //, no backslash tricks."""
    value = (value or "").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value or any(ord(c) < 32 for c in value):
        return "/"
    if value.startswith("/api/"):
        return "/"
    return value


def callback_url(request: Request) -> str:
    from ...services.users import public_url

    base = public_url() or str(request.base_url).rstrip("/")
    return base + "/api/auth/github/callback"


def _to_login(error: str) -> RedirectResponse:
    return RedirectResponse("/login?" + urlencode({"error": error}), status_code=303)


@router.get("/github/start", summary="Sign in with GitHub (browser)", openapi_extra=PUBLIC_OP, description=describe(PUBLIC, "Redirects to GitHub. ?next= is where to land afterwards."))
def github_start(request: Request, next: str = "/"):
    from ...services.users import github_authorize_url, github_enabled

    if not github_enabled():
        raise ApiError(404, "GitHub sign-in is not set up.")
    state = secrets.token_urlsafe(24)
    request.session[STATE_KEY] = state
    request.session[NEXT_KEY] = safe_next(next)
    return RedirectResponse(github_authorize_url(state, callback_url(request)), status_code=303)


@router.get("/github/callback", summary="GitHub sign-in callback", openapi_extra=PUBLIC_OP, description=describe(PUBLIC))
def github_callback(request: Request, code: str = "", state: str = "", error: str = "", db: Connection = Db):
    from ...services import users

    expected = request.session.pop(STATE_KEY, None)
    target = safe_next(str(request.session.pop(NEXT_KEY, "/") or "/"))
    if not users.github_enabled():
        return _to_login("GitHub sign-in is not set up.")
    if error != "":
        return _to_login("GitHub sign-in was cancelled.")
    if not isinstance(expected, str) or expected == "" or not secrets.compare_digest(expected.encode(), state.encode()):
        return _to_login("The sign-in expired. Try again.")
    if code == "":
        return _to_login("GitHub sent no code. Try again.")
    try:
        identity = users.github_identity(code, callback_url(request))
        login = str(identity.get("login") or "")
        if login and not users.may_sign_in(login):  # no account is made for someone not on the allowlist
            return _to_login(users.NOT_ALLOWED.format(login=login))
        user = users.upsert_github_user(db, identity)
    except (ValueError, RuntimeError) as e:
        return _to_login(str(e))
    start_user_session(request, int(user["id"]))
    return RedirectResponse(target, status_code=303)
