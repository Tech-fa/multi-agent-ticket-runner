"""Token budgets (services/budgets.py): each user sets their own per project; the admin can read anyone's, not change it."""

from __future__ import annotations


from fastapi import APIRouter, Request

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, ok, require_project_member, require_web_session, user_of
from ..forms import read_body
from ..openapi import ANY, SIGNED_IN_ERRORS, describe
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api", tags=["budgets"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


@router.get("/projects/{project_id}/budget", summary="Your token budget for this project",
            description=describe(ANY, "`trun work` reads it before every job for that project."))
def my_project_budget(project_id: int, request: Request, db: Connection = Db):
    """{max_tokens|null, period, timezone, window_start, resets_at, resets_at_local, used, remaining, exceeded,
    runs, breakdown: {input, output, cache_read, cache_write}, summary, project_id}."""
    from ...services.budgets import budget_status

    require_project_member(db, request, project_id)
    return ok(budget_status(db, int(user_of(request)["id"]), project_id))


@router.put("/projects/{project_id}/budget", summary="Set your token budget for this project",
            openapi_extra=json_body(s.BudgetIn),
            description=describe(ANY, "{max_tokens: int|null, period: day|week|month, timezone: IANA name}. null removes the limit. A soft limit: a job already running finishes."))
async def set_my_project_budget(project_id: int, request: Request, db: Connection = Db):
    """{max_tokens: int|null, period: day|week|month, timezone: IANA name}. null removes the limit. A missing
    period or timezone keeps the current one."""
    from ...services.budgets import get_budget, set_budget

    require_web_session(request, db)
    require_project_member(db, request, project_id)
    body, _ = await read_body(request)
    uid = int(user_of(request)["id"])
    if "max_tokens" not in body:
        raise ValueError("max_tokens is required (a number of tokens, or null for no limit).")
    current = get_budget(db, uid, project_id)
    status = set_budget(db, uid, project_id, body.get("max_tokens"), body.get("period", current["period"]),
                        body.get("timezone", current["timezone"]))
    notice = "Removed the token limit." if status["max_tokens"] is None else "Saved the token budget."
    return ok({**status, "notice": notice})


@router.get("/projects/{project_id}/users/{user_id}/budget", summary="Someone's token budget for this project",
            description=describe(ANY + " The admin reads anyone's; others only their own."))
def user_project_budget(project_id: int, user_id: int, request: Request, db: Connection = Db):
    """The admin reads anyone's budget status on this project (read-only). A user may read their own."""
    from ...db import fetch_one
    from ...services.budgets import budget_status
    from ...services.users import is_admin

    require_project_member(db, request, project_id)
    viewer = user_of(request)
    if not is_admin(viewer) and int(viewer["id"]) != user_id:
        raise ApiError(403, "Only the admin can see another person's token budget.")
    if fetch_one(db, "SELECT id FROM users WHERE id = :id", {"id": user_id}) is None:
        raise ApiError(404, "That user does not exist.")
    return ok(budget_status(db, user_id, project_id))