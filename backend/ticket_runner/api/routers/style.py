"""The project's style page: edit it (project.php #style) and serve it sandboxed (style-page.php)."""

from __future__ import annotations


from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from ...db import Connection
from ..deps import SIGNED_IN, Db, ok, require_project_member, require_project_owner, require_web_session
from ..forms import read_body, text
from ..openapi import MEMBER, OWNER, SIGNED_IN_ERRORS, describe

router = APIRouter(prefix="/api/projects", tags=["style"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)

# style-page.php: its scripts run, but it gets no access to this app.
STYLE_PAGE_CSP = (
    "sandbox allow-scripts; default-src 'none'; img-src data: https:; font-src data: https:; "
    "style-src 'unsafe-inline' https:; script-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; "
    "frame-ancestors 'self'"
)


@router.get("/{project_id}/style", summary="Get the style guide", description=describe(MEMBER))
def style_get(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_style

    require_project_member(db, request, project_id)
    return ok({"style": project_style(db, project_id)})


@router.put("/{project_id}/style", summary="Save the style guide", description=describe(OWNER, "{style}. Saving it empty, or with remove: true, deletes it."))
async def style_save(project_id: int, request: Request, db: Connection = Db):
    """Saving it empty, or with remove: "yes"/true, deletes it."""
    from ...services.projects import save_project_style

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    remove = body.get("remove") in ("yes", True)
    save_project_style(db, project_id, "" if remove else text(body, "style"))
    return ok({"notice": "Removed the style page." if remove else "Saved the style page."})


@router.delete("/{project_id}/style", summary="Delete the style guide", description=describe(OWNER))
def style_remove(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import save_project_style

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    save_project_style(db, project_id, "")
    return ok({"notice": "Removed the style page."})


@router.get("/{project_id}/style-page", summary="The style guide as a page", description=describe(MEMBER))
def style_page(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_style

    require_project_member(db, request, project_id)
    body = project_style(db, project_id)
    if body == "":
        return PlainTextResponse("This project has no style page.", status_code=404,
                                 headers={"Cache-Control": "private, no-store"})
    return Response(body, media_type="text/html; charset=utf-8", headers={
        "Content-Security-Policy": STYLE_PAGE_CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "private, no-store",
        # The project page previews it in a frame of this app.
        "X-Frame-Options": "SAMEORIGIN",
    })
