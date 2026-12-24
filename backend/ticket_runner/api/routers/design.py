"""A project's design theme (services/design.py): the starter themes, the project's design state, setting it up
from a theme or a description (a design ticket; a member's call becomes a proposal), skipping it, and the
repository's design page served sandboxed like the style page. Documented in docs/design.md."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, ok, require_project_member, require_project_owner, require_web_session, user_of
from ..forms import read_body
from ..openapi import MEMBER, OWNER, PROPOSE, SIGNED_IN_ERRORS, describe, errors
from .. import schemas as s
from ..schemas import json_body
from .style import STYLE_PAGE_CSP

router = APIRouter(prefix="/api", tags=["design"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


def _html(body: str) -> Response:
    """A design page: its scripts run sandboxed, with no access to this app (the style page's headers)."""
    return Response(body, media_type="text/html; charset=utf-8", headers={
        "Content-Security-Policy": STYLE_PAGE_CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, no-store",
        "X-Frame-Options": "SAMEORIGIN",
    })


def _not_found(message: str) -> PlainTextResponse:
    return PlainTextResponse(message, status_code=404, headers={"Cache-Control": "private, no-store"})


@router.get("/design-themes", summary="List the starter design themes", description=describe("**Auth:** any signed-in user.", "[{id, name, description, preview_url}]. See docs/design.md."))
def themes_list():
    """The starter themes: [{id, name, description, preview_url}]."""
    from ...services.design import theme_list

    return ok({"themes": theme_list()})


@router.get("/design-themes/{theme_id}", summary="A starter theme's page", responses={200: {"content": {"text/html": {}}, "description": "The page, sandboxed (its own CSP)."}}, description=describe("**Auth:** any signed-in user."))
def theme_page(theme_id: str):
    """The starter theme's HTML, sandboxed."""
    from ...services.design import theme_html

    body = theme_html(theme_id)
    if body is None:
        return _not_found("There is no such starter theme.")
    return _html(body)


@router.get("/projects/{project_id}/design", summary="A project's design state", description=describe(MEMBER, "{design: {state, path, has_repo, skipped, ticket_key, ticket_status, html_url, sha, fetched_at, request}}."))
def design_get(project_id: int, request: Request, db: Connection = Db):
    """{design: {state, path, has_repo, skipped, ticket_key, ticket_status, html_url, sha, fetched_at, request}}."""
    from ...services.design import design_state

    project, role = require_project_member(db, request, project_id)
    return ok({"design": design_state(db, project), "can_edit": role in ("owner", "admin")})


@router.post("/projects/{project_id}/design", status_code=201, summary="Set up the design theme", openapi_extra=json_body(s.DesignSetIn), responses={202: {"model": s.ProposalSent, "description": "The caller is a member: it waits for an owner."}, **errors(409)}, description=describe(PROPOSE, "{theme} or {description}: creates the design ticket; the other implement tickets wait for it. 409 when a design ticket is already open. See docs/design.md."))
async def design_set(project_id: int, request: Request, db: Connection = Db):
    """{theme: id} or {description: text}: creates the design ticket (201). A member's call is a proposal (202).
    409 when a design ticket is already open."""
    from ...services.design import DesignTicketOpen, design_state, set_design
    from .proposals import send_proposal

    require_web_session(request, db)
    project, role = require_project_member(db, request, project_id)
    body, _ = await read_body(request)
    payload = {k: body.get(k) for k in ("theme", "description") if body.get(k) not in (None, "")}
    try:
        if role not in ("owner", "admin"):
            return send_proposal(db, request, project, "design_set", "", payload, body)
        result = set_design(db, project, payload, user_of(request))
    except DesignTicketOpen as e:
        raise ApiError(409, str(e)) from None
    from ...services.projects import project_by_id

    fresh = project_by_id(db, project_id) or project
    return ok({"design": design_state(db, fresh), "key": result["key"],
               "notice": "Created " + result["key"] + ", the design ticket. Other tickets wait until it is done."}, 201)


@router.post("/projects/{project_id}/design/skip", summary="Skip the design (no UI)", description=describe(OWNER, "Nothing waits for a design."))
def design_skip(project_id: int, request: Request, db: Connection = Db):
    """Owner: this project has no UI, so no design. Nothing waits for one."""
    from ...services.design import design_state, set_design_skipped
    from ...services.projects import project_by_id

    require_web_session(request, db)
    project, _ = require_project_owner(db, request, project_id)
    set_design_skipped(db, project, True, user_of(request))
    return ok({"design": design_state(db, project_by_id(db, project_id) or project), "notice": "Skipped the design theme."})


@router.delete("/projects/{project_id}/design/skip", summary="Undo skipping the design", description=describe(OWNER))
def design_unskip(project_id: int, request: Request, db: Connection = Db):
    from ...services.design import design_state, set_design_skipped
    from ...services.projects import project_by_id

    require_web_session(request, db)
    project, _ = require_project_owner(db, request, project_id)
    set_design_skipped(db, project, False, user_of(request))
    return ok({"design": design_state(db, project_by_id(db, project_id) or project),
               "notice": "The design theme is no longer skipped."})


@router.get("/projects/{project_id}/design/page", summary="The repository's design page", responses={200: {"content": {"text/html": {}}, "description": "The page, sandboxed (its own CSP)."}}, description=describe(MEMBER, "The copy read from the base branch, sandboxed. 404 text when there is none."))
def design_page(project_id: int, request: Request, db: Connection = Db):
    """The repository's design page (the copy read from the base branch), sandboxed."""
    from ...services.design import cached_design

    require_project_member(db, request, project_id)
    found = cached_design(db, project_id, content=True)
    if found is None:
        return _not_found("This project's repository has no design page yet.")
    return _html(str(found["content"]))
