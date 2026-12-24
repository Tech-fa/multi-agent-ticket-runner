"""Joining projects and managing their members: the project directory, join/leave, and the admin's decisions."""

from __future__ import annotations


from fastapi import APIRouter, Request

from ...db import Connection
from ..deps import (
    SIGNED_IN,
    AdminUser,
    Db,
    ok,
    project_or_404,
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
            description=describe(ANY, "Every project's id and name, nothing else."))
def project_directory(db: Connection = Db):
    """Every project's id and name, so a signed-in person can pick one to join. Nothing else."""
    from ...services.projects import list_projects

    return ok({"projects": [{"id": int(p["id"]), "name": str(p["name"])} for p in list_projects(db)]})


@router.post("/projects/{project_id}/join", status_code=201, summary="Ask to join a project", response_model=s.JoinOut,
             openapi_extra=json_body(s.JoinIn, required=False),
             description=describe(ANY, "The project's owners (or the admin) approve or reject the request "
                                       "(POST /api/projects/{project_id}/requests/{id}/approve)."))
async def project_join(project_id: int, request: Request, db: Connection = Db):
    from ...services.members import membership_out, request_join

    project = project_or_404(db, project_id)
    body, _ = await read_body(request)
    row = request_join(db, user_of(request), project_id, text(body, "note"))
    return ok({"membership": membership_out({**row, "project_name": project["name"]}),
               "notice": "Asked to join " + str(project["name"]) + ". Its owners decide."}, 201)


@router.post("/projects/{project_id}/leave", summary="Leave a project", response_model=s.NoticeOut, description=describe(ANY))
def project_leave(project_id: int, request: Request, db: Connection = Db):
    from ...services.members import leave_project

    project = project_or_404(db, project_id)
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
