"""Token budgets (services/budgets.py): each user sets their own; the admin can read anyone's, not change it."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request

from ..deps import SIGNED_IN, ApiError, Db, ok, user_of
from ..forms import read_body

router = APIRouter(prefix="/api", tags=["budgets"], dependencies=SIGNED_IN)


@router.get("/me/budget")
def my_budget(request: Request, db: sqlite3.Connection = Db):
    """{max_tokens|null, period, timezone, window_start, resets_at, resets_at_local, used, remaining, exceeded,
    runs, breakdown: {input, output, cache_read, cache_write}, summary}. `trun work` reads it before every job."""
    from ...services.budgets import budget_status

    return ok(budget_status(db, int(user_of(request)["id"])))


@router.put("/me/budget")
async def set_my_budget(request: Request, db: sqlite3.Connection = Db):
    """{max_tokens: int|null, period: day|week|month, timezone: IANA name}. null removes the limit. A missing
    period or timezone keeps the current one."""
    from ...services.budgets import get_budget, set_budget

    body, _ = await read_body(request)
    uid = int(user_of(request)["id"])
    if "max_tokens" not in body:
        raise ValueError("max_tokens is required (a number of tokens, or null for no limit).")
    current = get_budget(db, uid)
    status = set_budget(db, uid, body.get("max_tokens"), body.get("period", current["period"]),
                        body.get("timezone", current["timezone"]))
    notice = "Removed the token limit." if status["max_tokens"] is None else "Saved the token budget."
    return ok({**status, "notice": notice})


@router.get("/users/{user_id}/budget")
def user_budget(user_id: int, request: Request, db: sqlite3.Connection = Db):
    """The admin reads anyone's budget status (read-only). A user may read their own."""
    from ...db import fetch_one
    from ...services.budgets import budget_status
    from ...services.users import is_admin

    viewer = user_of(request)
    if not is_admin(viewer) and int(viewer["id"]) != user_id:
        raise ApiError(403, "Only the admin can see another person's token budget.")
    if fetch_one(db, "SELECT id FROM users WHERE id = :id", {"id": user_id}) is None:
        raise ApiError(404, "That user does not exist.")
    return ok(budget_status(db, user_id))
