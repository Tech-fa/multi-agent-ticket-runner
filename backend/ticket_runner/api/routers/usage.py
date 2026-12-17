"""Token usage: the /usage dashboard and a card's run history. Visibility is decided in services/usage.py."""

from __future__ import annotations


from fastapi import APIRouter, Request

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, ok, user_of
from ..openapi import ANY, MEMBER, SIGNED_IN_ERRORS, describe

router = APIRouter(prefix="/api", tags=["usage"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


@router.get("/usage", summary="Token usage totals", description=describe(ANY + " You see the runs of the projects you can see.", "Over UTC days from..to (inclusive), grouped by ?group=user|project|ticket|kind|agent|model|day. Filters: ?project_id=, ?user_id=, ?kind=."))
def usage(request: Request, db: Connection = Db, project_id: int = 0, user_id: int = 0, kind: str = "",
          group: str = "user"):
    """Totals and one grouping of the job runs the viewer may see, over UTC days from..to (inclusive)."""
    from ...services.usage import UsageForbidden, UsageNotFound, usage_report

    params = request.query_params
    try:
        return ok(usage_report(db, user_of(request), params.get("from", ""), params.get("to", ""), project_id, user_id,
                               kind, group))
    except UsageNotFound as e:
        raise ApiError(404, str(e)) from None
    except UsageForbidden as e:
        raise ApiError(403, str(e)) from None


@router.get("/tickets/{key}/runs", summary="A ticket's job runs", description=describe(MEMBER))
def ticket_runs(key: str, request: Request, db: Connection = Db):
    """Every job run of the ticket (kind, who, agent, model, duration, outcome, tokens), for anyone in its project."""
    from ...services.usage import ticket_runs as runs
    from .tickets import _ticket_for

    _ticket_for(db, request, key)
    return ok(runs(db, key))
