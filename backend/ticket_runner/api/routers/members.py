"""Joining projects and managing their members: the project directory, join/leave, invitations, and the admin's
decisions."""

from __future__ import annotations


from fastapi import APIRouter, Request

from ...db import Connection
from ..deps import (
    SIGNED_IN,
    AdminUser,
    ApiError,
    Db,
    ok,
    project_or_404,
    project_role,
    require_project_member,
    require_project_owner,
    require_web_session,
    user_of,
)
from ..forms import read_body, text
from ..openapi import ADMIN, ANY, MEMBER, OWNER, SIGNED_IN_ERRORS, describe
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api", tags=["members"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


@router.get("/projects/directory", summary="List every project to join", response_model=s.DirectoryOut,
            description=describe(ANY, "Every project's id and name, nothing else. A hidden project is listed only for its "
                                      "members and the admin."))
def project_directory(request: Request, db: Connection = Db):
    """Every project's id and name, so a signed-in person can pick one to join. Nothing else."""
    from ...services.members import hidden_from
    from ...services.projects import list_projects

    unseen = set(hidden_from(db, user_of(request)))
    return ok({"projects": [{"id": int(p["id"]), "name": str(p["name"])} for p in list_projects(db)
                            if int(p["id"]) not in unseen]})


@router.post("/projects/{project_id}/join", status_code=201, summary="Ask to join a project", response_model=s.JoinOut,
             openapi_extra=json_body(s.JoinIn, required=False),
             description=describe(ANY, "The project's owners (or the admin) approve or reject the request "
                                       "(POST /api/projects/{project_id}/requests/{id}/approve). 404 for a hidden project."))
async def project_join(project_id: int, request: Request, db: Connection = Db):
    from ...services.members import membership_out, request_join
    from ...services.projects import project_hidden

    project = project_or_404(db, project_id)
    if project_hidden(project) and project_role(db, user_of(request), project_id) is None:
        raise ApiError(404, "That project does not exist.")  # nobody can ask to join it: only an invitation works
    body, _ = await read_body(request)
    row = request_join(db, user_of(request), project_id, text(body, "note"))
    return ok({"membership": membership_out({**row, "project_name": project["name"]}),
               "notice": "Asked to join " + str(project["name"]) + ". Its owners decide."}, 201)


@router.post("/projects/{project_id}/leave", summary="Leave a project", response_model=s.NoticeOut, description=describe(ANY))
def project_leave(project_id: int, request: Request, db: Connection = Db):
    from ...services.members import ACTIVE, leave_project, membership
    from ...services.projects import project_hidden

    project = project_or_404(db, project_id)
    if project_hidden(project) and project_role(db, user_of(request), project_id) is None:
        row = membership(db, project_id, int(user_of(request)["id"]))
        if row is None or row["status"] not in ACTIVE:  # a request sent before it was hidden can still be cancelled
            raise ApiError(404, "That project does not exist.")
    leave_project(db, int(user_of(request)["id"]), project_id)
    request.session.pop("project_id", None)
    return ok({"notice": "You left " + str(project["name"]) + "."})


@router.get("/projects/{project_id}/members", summary="List a project's members", response_model=s.MembersOut,
            description=describe(MEMBER, "The approved owners and members, owners first."))
def project_members(project_id: int, request: Request, db: Connection = Db):
    """The approved owners and members. Anyone in the project can see who else is."""
    from ...services.members import list_members

    require_project_member(db, request, project_id)
    return ok({"project_id": project_id, "members": list_members(db, project_id)})


@router.put("/projects/{project_id}/members/{user_id}", summary="Make a member an owner, or back", response_model=s.MembersNotice,
            openapi_extra=json_body(s.RoleIn), description=describe(ADMIN))
async def project_member_role(project_id: int, user_id: int, request: Request, db: Connection = Db,
                              admin: dict = AdminUser):
    from ...services.members import list_members, set_member_role

    project_or_404(db, project_id)
    body, _ = await read_body(request)
    role = text(body, "role")
    set_member_role(db, project_id, user_id, role)
    return ok({"members": list_members(db, project_id), "notice": "Saved the role."})


@router.delete("/projects/{project_id}/members/{user_id}", summary="Remove someone from a project",
               response_model=s.MembersNotice, description=describe(ADMIN))
def project_member_remove(project_id: int, user_id: int, db: Connection = Db, admin: dict = AdminUser):
    from ...services.members import list_members, remove_member

    project_or_404(db, project_id)
    remove_member(db, project_id, user_id, int(admin["id"]))
    return ok({"members": list_members(db, project_id), "notice": "Removed them from the project."})


# --- a project's own requests, decided by its owners ------------------------------------------------------

@router.get("/projects/{project_id}/requests", summary="List a project's pending join requests",
            response_model=s.JoinRequestsOut, description=describe(OWNER, "Oldest first, with each person's GitHub access."))
def project_requests(project_id: int, request: Request, db: Connection = Db):
    from ...services.members import pending_requests

    require_project_owner(db, request, project_id)
    return ok({"requests": pending_requests(db, project_id)})


async def _owner_decides(project_id: int, request_id: int, approve: bool, request: Request, db: Connection):
    from ...services.members import decide_request

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    decide_request(db, request_id, approve, int(user_of(request)["id"]), text(body, "note"), project_id)
    return ok({"id": request_id, "notice": "Approved the request." if approve else "Rejected the request."})


@router.post("/projects/{project_id}/requests/{request_id}/approve", summary="Approve a request to join your project",
             response_model=s.IdNotice, openapi_extra=json_body(s.NoteIn, required=False),
             description=describe(OWNER, "The person joins as a member."))
async def project_request_approve(project_id: int, request_id: int, request: Request, db: Connection = Db):
    return await _owner_decides(project_id, request_id, True, request, db)


@router.post("/projects/{project_id}/requests/{request_id}/reject", summary="Reject a request to join your project",
             response_model=s.IdNotice, openapi_extra=json_body(s.NoteIn, required=False), description=describe(OWNER))
async def project_request_reject(project_id: int, request_id: int, request: Request, db: Connection = Db):
    return await _owner_decides(project_id, request_id, False, request, db)


# --- invitations ------------------------------------------------------------------------------------------

@router.get("/projects/{project_id}/invitations", summary="List a project's open invitations",
            response_model=s.InvitationsOut, description=describe(OWNER, "Oldest first."))
def project_invitations(project_id: int, request: Request, db: Connection = Db):
    from ...services.invitations import open_invitations

    require_project_owner(db, request, project_id)
    return ok({"invitations": open_invitations(db, project_id)})


@router.post("/projects/{project_id}/invitations", status_code=201, summary="Invite a person to a project",
             response_model=s.InvitationSaved, openapi_extra=json_body(s.InviteIn),
             description=describe(OWNER, "By GitHub username, as a member. The invitation is tied to the account's GitHub id. "
                                         "They become a member when they accept. Browser only."))
async def project_invite(project_id: int, request: Request, db: Connection = Db):
    from ...services.invitations import invite, not_allowed_notice

    require_web_session(request, db)
    project, _ = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    made = invite(db, project, user_of(request), text(body, "login"))
    notice = "Invited " + made["login"] + ". They become a member when they accept."
    if not made["may_sign_in"]:
        notice = "Invited " + made["login"] + ". " + not_allowed_notice(made["login"])
    return ok({"invitation": made, "notice": notice}, 201)


@router.delete("/projects/{project_id}/invitations/{invitation_id}", summary="Cancel an invitation",
               response_model=s.IdNotice, description=describe(OWNER, "Browser only. 404 when it is not open."))
def project_invitation_cancel(project_id: int, invitation_id: int, request: Request, db: Connection = Db):
    from ...services.invitations import InvitationNotFound, cancel_invitation

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    try:
        cancel_invitation(db, project_id, invitation_id, int(user_of(request)["id"]))
    except InvitationNotFound as e:
        raise ApiError(404, str(e)) from None
    return ok({"id": invitation_id, "notice": "Cancelled the invitation."})


@router.get("/invitations", summary="List your open invitations", response_model=s.MyInvitationsOut,
            description=describe(ANY, "Each project's name and who sent it, nothing else."))
def my_invitations(request: Request, db: Connection = Db):
    from ...services.invitations import my_invitations as mine

    return ok({"invitations": mine(db, user_of(request))})


def _answer(invitation_id: int, accept: bool, request: Request, db: Connection) -> dict:
    from ...services.invitations import InvitationNotFound, answer_invitation

    require_web_session(request, db)
    try:
        return answer_invitation(db, user_of(request), invitation_id, accept)
    except InvitationNotFound as e:
        raise ApiError(404, str(e)) from None


@router.post("/invitations/{invitation_id}/accept", summary="Accept an invitation", response_model=s.InvitationAccepted,
             description=describe(ANY, "You join as a member. Browser only. 404 unless it is your own open invitation."))
def invitation_accept(invitation_id: int, request: Request, db: Connection = Db):
    done = _answer(invitation_id, True, request, db)
    return ok({"project_id": done["project_id"], "notice": "You joined " + done["project_name"] + "."})


@router.post("/invitations/{invitation_id}/decline", summary="Decline an invitation", response_model=s.IdNotice,
             description=describe(ANY, "Browser only. 404 unless it is your own open invitation."))
def invitation_decline(invitation_id: int, request: Request, db: Connection = Db):
    done = _answer(invitation_id, False, request, db)
    return ok({"id": invitation_id, "notice": "Declined the invitation to " + done["project_name"] + "."})


# --- the admin's inbox -------------------------------------------------------------------------------

@router.get("/admin/requests", summary="List pending join requests", response_model=s.JoinRequestsOut,
            description=describe(ADMIN))
def admin_requests(db: Connection = Db, admin: dict = AdminUser):
    from ...services.members import pending_requests

    return ok({"requests": pending_requests(db)})


async def _decide(request_id: int, approve: bool, request: Request, db: Connection, admin: dict):
    from ...services.members import decide_request

    body, _ = await read_body(request)
    decide_request(db, request_id, approve, int(admin["id"]), text(body, "note"))
    return ok({"id": request_id, "notice": "Approved the request." if approve else "Rejected the request."})


@router.post("/admin/requests/{request_id}/approve", summary="Approve a join request", response_model=s.IdNotice,
             openapi_extra=json_body(s.NoteIn, required=False), description=describe(ADMIN, "The person joins as a member."))
async def admin_request_approve(request_id: int, request: Request, db: Connection = Db, admin: dict = AdminUser):
    return await _decide(request_id, True, request, db, admin)


@router.post("/admin/requests/{request_id}/reject", summary="Reject a join request", response_model=s.IdNotice,
             openapi_extra=json_body(s.NoteIn, required=False), description=describe(ADMIN))
async def admin_request_reject(request_id: int, request: Request, db: Connection = Db, admin: dict = AdminUser):
    return await _decide(request_id, False, request, db, admin)
