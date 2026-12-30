"""Public boards, view-only share links, and the owner's switches for both.

The read endpoints need no login. They never call reconcile() and never change the session's project.
A private project, a missing one, and a wrong, replaced or turned-off share link all answer 404 with the
same sentence, so a visitor cannot tell which projects exist.
"""

from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ...db import Connection
from ..deps import (
    SIGNED_IN,
    ApiError,
    Db,
    chrome_hue,
    chrome_initials,
    client_address,
    ok,
    project_role,
    require_project_owner,
    require_web_session,
    session_user,
)
from ..forms import read_body
from ..openapi import OWNER, PUBLIC, PUBLIC_OP, SIGNED_IN_ERRORS, describe, errors
from .. import schemas as s
from ..schemas import json_body
from .projects import _flag

UNAVAILABLE = "This board is not available."
SHARE_LIMIT = 60
SHARE_WINDOW = 60.0

router = APIRouter(prefix="/api", tags=["sharing"])
owner_router = APIRouter(prefix="/api/projects", tags=["sharing"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


class RateLimiter:
    """At most `limit` hits per key in a sliding window. In memory: one process, reset on restart."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit = limit
        self.window = window
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            recent = [t for t in self.hits.get(key, []) if now - t < self.window]
            if len(recent) >= self.limit:
                self.hits[key] = recent
                return False
            recent.append(now)
            self.hits[key] = recent
            if len(self.hits) > 10_000:
                self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < self.window}
            return True


def _limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "share_limiter", None)
    if limiter is None:
        limiter = RateLimiter(SHARE_LIMIT, SHARE_WINDOW)
        request.app.state.share_limiter = limiter
    return limiter


def _limit(request: Request) -> None:
    if not _limiter(request).allow(client_address(request)):
        raise ApiError(429, "Too many requests from here. Wait a minute.")


def _unavailable() -> None:
    raise ApiError(404, UNAVAILABLE)


def _public_headers(share: bool = False) -> dict[str, str]:
    headers = {"X-Robots-Tag": "noindex", "Cache-Control": "no-store"}
    if share:
        headers["Referrer-Policy"] = "no-referrer"
    return headers


def _json(data: dict, share: bool = False) -> JSONResponse:
    response = ok(data)
    for name, value in _public_headers(share).items():
        response.headers[name] = value
    return response


def _base(request: Request) -> str:
    from ...services.users import public_url

    return public_url() or str(request.base_url).rstrip("/")


def _opens_real_board(db: Connection, user: dict | None, project: dict) -> bool:
    """A signed-in visitor goes from a share link to the real board. Not when the project is hidden and they are not
    in it: there is no page for them there, so they read the shared view like a signed-out visitor."""
    from ...services.projects import project_hidden

    return user is not None and (not project_hidden(project) or project_role(db, user, int(project["id"])) is not None)


def _share_project(db: Connection, code: str) -> dict:
    from ...services.sharing import project_by_share_code

    project = project_by_share_code(db, code)
    if project is None:
        _unavailable()
    assert project is not None
    return project


# --- public reads (no login) -------------------------------------------------------------------------

@router.get("/public/projects", summary="Public projects",
            response_model=s.PublicProjectListOut, openapi_extra=PUBLIC_OP, responses=errors(429),
            description=describe(PUBLIC, "Every project whose board is public: id, name, hue and initials. "
                                         "Private projects are left out."))
def public_projects(request: Request, db: Connection = Db):
    from ...services.sharing import list_public_projects, public_project_out

    _limit(request)
    projects = []
    for project in list_public_projects(db):
        name = str(project["name"])
        projects.append(public_project_out(project, chrome_hue(name), chrome_initials(name)))
    return _json({"projects": projects})


@router.get("/public/projects/{project_id}/board", summary="A public project's board",
            response_model=s.PublicBoardOut, openapi_extra=PUBLIC_OP, responses=errors(404, 429),
            description=describe(PUBLIC, "Name, columns and each ticket's key, title and priority. "
                                         "404 when the project is missing or not public."))
def public_board(project_id: int, request: Request, db: Connection = Db):
    from ...services.sharing import public_board_out, public_project

    _limit(request)
    project = public_project(db, project_id)
    if project is None:
        _unavailable()
    assert project is not None
    return _json(public_board_out(db, project))


@router.get("/share/{code}", summary="A view-only share link's board",
            openapi_extra=PUBLIC_OP, responses=errors(404, 429),
            description=describe(PUBLIC, "Signed out: the board. Signed in: {redirect} to the real board (the board itself "
                                         "for someone outside a hidden project). "
                                         "404 when the link is wrong, replaced or turned off."))
def share_board(code: str, request: Request, db: Connection = Db):
    from ...services.sharing import share_board_out

    _limit(request)
    project = _share_project(db, code)
    user = session_user(db, request)
    if _opens_real_board(db, user, project):
        return _json({"redirect": "/projects/" + str(int(project["id"])) + "/board"}, share=True)
    return _json(share_board_out(db, project), share=True)


@router.get("/share/{code}/tickets/{key}", summary="A ticket on a view-only share link",
            response_model=s.ShareTicketOut, openapi_extra=PUBLIC_OP, responses=errors(404, 429),
            description=describe(PUBLIC, "Title, details, status, priority, epic, dependencies, goal, scope "
                                         "and acceptance criteria. A Needs human ticket is marked Needs human, with no note."))
def share_ticket(code: str, key: str, request: Request, db: Connection = Db):
    from ...services.sharing import share_ticket_out
    from ...services.tickets import load_ticket

    _limit(request)
    project = _share_project(db, code)
    user = session_user(db, request)
    if _opens_real_board(db, user, project):
        return _json({"redirect": "/projects/" + str(int(project["id"])) + "/board?edit=" + key}, share=True)
    try:
        ticket = load_ticket(db, key)
    except ValueError:
        _unavailable()
        raise
    if int(ticket.get("project_id") or 0) != int(project["id"]):
        _unavailable()
    return _json(share_ticket_out(db, project, ticket), share=True)


# --- owners: the switches -----------------------------------------------------------------------------

@owner_router.get("/{project_id}/sharing", summary="A project's public board and share link",
                  response_model=s.SharingOut, description=describe(OWNER))
def sharing_get(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.sharing import sharing_out

    require_project_owner(db, request, project_id)
    project = project_by_id(db, project_id)
    assert project is not None
    return ok(sharing_out(project, _base(request)))


@owner_router.put("/{project_id}/public-board", summary="Turn a project's public board on or off",
                  response_model=s.SharingOut, openapi_extra=json_body(s.PublicBoardIn),
                  description=describe(OWNER, "Off by default. Takes effect on the next request. 400 while the project is hidden."))
async def public_board_set(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.sharing import set_public_board, sharing_out

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    set_public_board(db, project_id, _flag(body.get("enabled")))
    project = project_by_id(db, project_id)
    assert project is not None
    return ok(sharing_out(project, _base(request)))


@owner_router.post("/{project_id}/share-link", summary="Create a view-only share link",
                   response_model=s.SharingOut, description=describe(OWNER, "Replaces a previous link if one exists."))
def share_link_create(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.sharing import create_share_link, share_code_of, sharing_out

    require_web_session(request, db)
    project, _ = require_project_owner(db, request, project_id)
    if share_code_of(project) != "":
        raise ApiError(400, "This project already has a share link. Replace it or turn it off.")
    create_share_link(db, project_id)
    saved = project_by_id(db, project_id)
    assert saved is not None
    return ok(sharing_out(saved, _base(request)))


@owner_router.post("/{project_id}/share-link/replace", summary="Replace a view-only share link",
                   response_model=s.SharingOut, description=describe(OWNER, "The old link stops working."))
def share_link_replace(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.sharing import create_share_link, share_code_of, sharing_out

    require_web_session(request, db)
    project, _ = require_project_owner(db, request, project_id)
    if share_code_of(project) == "":
        raise ApiError(400, "This project has no share link.")
    create_share_link(db, project_id)
    saved = project_by_id(db, project_id)
    assert saved is not None
    return ok(sharing_out(saved, _base(request)))


@owner_router.delete("/{project_id}/share-link", summary="Turn off a view-only share link",
                     response_model=s.SharingOut, description=describe(OWNER, "The link stops working on the next request."))
def share_link_off(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.sharing import clear_share_link, sharing_out

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    clear_share_link(db, project_id)
    saved = project_by_id(db, project_id)
    assert saved is not None
    return ok(sharing_out(saved, _base(request)))
