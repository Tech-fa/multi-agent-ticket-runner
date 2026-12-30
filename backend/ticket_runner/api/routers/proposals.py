"""Proposals: a member's ticket or requirement change waits here for a project owner.

The write endpoints themselves (tickets, requirements, import, drafts) call send_proposal() when the caller is a
member. This router lists proposals and lets owners approve or reject them, and proposers withdraw them.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, Json, confirmed, ok, require_project_member, require_web_session, user_of, via_bearer
from ..forms import php_files, read_body, text
from ..openapi import ANY, MEMBER, OWNER, SIGNED_IN_ERRORS, describe
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api", tags=["proposals"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)

STALE_409 = {409: {"model": s.StaleOut, "description": "The target changed since the proposal was made. Approve with force, or reject."}}

SENT = "Sent to the project owners for approval."


def send_proposal(db: Connection, request: Request, project: dict, kind: str, target_key: str, payload: Any,
                  body: dict | None = None, uploads: list[UploadFile] | None = None) -> Json:
    """Store the member's change as a proposal: 202 {proposal, notice}. body may carry reason and from_ticket;
    so may the query string (for DELETE)."""
    from ...services.proposals import proposal_out, propose

    body = body or {}
    reason = text(body, "reason") or request.query_params.get("reason", "")
    from_ticket = text(body, "from_ticket") or request.query_params.get("from_ticket", "")
    user = user_of(request)
    via = "agent" if via_bearer(request) else "web"
    if uploads:
        with php_files(uploads) as files:
            pairs = list(zip(files["name"], files["tmp_name"]))
            row = propose(db, user, project, kind, target_key, payload, reason, via, from_ticket, pairs)
    else:
        row = propose(db, user, project, kind, target_key, payload, reason, via, from_ticket)
    return ok({"proposal": proposal_out(db, row), "notice": SENT}, 202)


def _errors(fn):
    """Service errors as API errors: not found 404, not allowed 403, stale 409 with the current state."""
    from ...services.proposals import ProposalForbidden, ProposalNotFound, StaleProposal

    try:
        return fn()
    except ProposalNotFound as e:
        raise ApiError(404, str(e)) from None
    except ProposalForbidden as e:
        raise ApiError(403, str(e)) from None
    except StaleProposal as e:
        return ok({"error": str(e), "stale": True, "current": e.current}, 409)


def _visible(db: Connection, request: Request, id: int) -> dict:
    from ...services.proposals import NOT_FOUND, ProposalNotFound, can_see, load_proposal

    try:
        row = load_proposal(db, id)
    except ProposalNotFound:
        raise ApiError(404, NOT_FOUND) from None
    if not can_see(db, user_of(request), row):
        raise ApiError(404, NOT_FOUND)
    return row


def _decider(db: Connection, request: Request, id: int) -> dict:
    """The proposal, for an owner of its project (or the admin). A member of the project gets 403; anyone else 404."""
    from ...services.members import project_role
    from ...services.proposals import NOT_FOUND, OWNER_ONLY, ProposalNotFound, load_proposal

    try:
        row = load_proposal(db, id)
    except ProposalNotFound:
        raise ApiError(404, NOT_FOUND) from None
    role = project_role(db, user_of(request), int(row["project_id"]))
    if role is None:
        raise ApiError(404, NOT_FOUND)
    if role not in ("owner", "admin"):
        raise ApiError(403, OWNER_ONLY)
    return row


@router.get("/projects/{project_id}/proposals", summary="List a project's proposals", response_model=s.ProposalsOut,
            description=describe(MEMBER, "Owners and the admin see every proposal of the project; a member sees their "
                                         "own. ?status=pending|approved|rejected|withdrawn."))
def project_proposals(project_id: int, request: Request, status: str = "", db: Connection = Db):
    """Owners see every proposal of the project; members see their own."""
    from ...services.proposals import list_proposals, pending_count

    _, role = require_project_member(db, request, project_id)
    owner = role in ("owner", "admin")
    user_id = None if owner else int(user_of(request)["id"])
    return ok({
        "project_id": project_id,
        "role": role,
        "can_decide": owner,
        "pending": pending_count(db, project_id) if owner else None,
        "proposals": list_proposals(db, project_id, status or None, user_id),
    })


@router.get("/me/proposals", summary="List your own proposals", response_model=s.MyProposalsOut,
            description=describe(ANY, "Across all projects. ?status= filters."))
def my_proposals(request: Request, status: str = "", db: Connection = Db):
    from ...services.proposals import list_proposals

    from ...services.members import hidden_from

    unseen = hidden_from(db, user_of(request))
    mine = list_proposals(db, None, status or None, int(user_of(request)["id"]))
    return ok({"proposals": [p for p in mine if p["project_id"] not in unseen]})


@router.get("/proposals/{id}", summary="Get a proposal", response_model=s.ProposalGetOut,
            description=describe(MEMBER + " A member sees only their own."))
def proposal_get(id: int, request: Request, db: Connection = Db):
    from ...services.members import project_role
    from ...services.proposals import proposal_out

    row = _visible(db, request, id)
    role = project_role(db, user_of(request), int(row["project_id"]))
    return ok({"proposal": proposal_out(db, row), "can_decide": role in ("owner", "admin")})


@router.post("/proposals/{id}/approve", summary="Approve a proposal", response_model=s.ProposalDecided,
             openapi_extra=json_body(s.ProposalApproveIn, required=False), responses=STALE_409,
             description=describe(OWNER, "Applies the change (or the owner's edited payload) as if the owner made it."))
async def proposal_approve(id: int, request: Request, db: Connection = Db):
    """{payload?, note?, force?}. payload: the owner's edited version (same shape as the proposal's)."""
    from ...services.proposals import approve, proposal_out

    require_web_session(request, db)
    _decider(db, request, id)
    body, _ = await read_body(request)
    payload = body.get("payload")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be an object.")

    def run():
        row = approve(db, user_of(request), id, payload, text(body, "note"), confirmed(body.get("force")))
        out = proposal_out(db, row)
        return ok({"proposal": out, "notice": "Approved. " + _applied(out)})

    return _errors(run)


def _applied(out: dict) -> str:
    result = out.get("result") or {}
    kind = out["kind"]
    if kind == "ticket_create":
        return "Added " + str(result.get("key", "")) + "."
    if kind == "ticket_delete":
        return "Deleted " + str(result.get("key", "")) + "."
    if kind in ("ticket_edit", "ticket_requeue"):
        return "Saved " + str(result.get("key", "")) + "."
    if kind == "requirement_add":
        return "Added " + str(result.get("id", "")) + "."
    if kind == "requirement_delete":
        return "Deleted " + str(result.get("id", "")) + "."
    if kind == "requirement_edit":
        return "Saved " + str(result.get("id", "")) + "."
    if kind == "import":
        from ...services.workitems import import_summary

        return import_summary(result.get("import") or {})
    if kind == "draft_queue":
        return "Draft " + str(result.get("draft_id", "")) + " is queued."
    return ""


@router.post("/proposals/{id}/reject", summary="Reject a proposal", response_model=s.ProposalDecided,
             openapi_extra=json_body(s.NoteIn, required=False), responses=STALE_409, description=describe(OWNER))
async def proposal_reject(id: int, request: Request, db: Connection = Db):
    from ...services.proposals import proposal_out, reject

    require_web_session(request, db)
    _decider(db, request, id)
    body, _ = await read_body(request)
    return _errors(lambda: ok({"proposal": proposal_out(db, reject(db, user_of(request), id, text(body, "note"))),
                               "notice": "Rejected."}))


@router.post("/proposals/{id}/withdraw", summary="Withdraw your proposal", response_model=s.ProposalDecided,
             responses=STALE_409, description=describe(ANY + " Only the proposer, while it is pending."))
def proposal_withdraw(id: int, request: Request, db: Connection = Db):
    from ...services.proposals import proposal_out, withdraw

    _visible(db, request, id)
    return _errors(lambda: ok({"proposal": proposal_out(db, withdraw(db, user_of(request), id)), "notice": "Withdrawn."}))


@router.get("/tickets/{key}/history", summary="A ticket's history", response_model=s.TicketHistoryOut,
            description=describe(MEMBER, "The ticket's events, oldest first."))
def ticket_history(key: str, request: Request, db: Connection = Db):
    """The ticket's events, oldest first (members)."""
    from ...services.events import ticket_history as history
    from .tickets import _ticket_for

    _ticket_for(db, request, key)
    return ok({"key": key, "events": history(db, key)})
