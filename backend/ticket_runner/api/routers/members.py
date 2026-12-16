"""Joining projects and managing their members: the project directory, join/leave, and the admin's decisions."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request

from ..deps import SIGNED_IN, AdminUser, Db, ok, project_or_404, require_project_member, user_of
from ..forms import read_body, text

router = APIRouter(prefix="/api", tags=["members"], dependencies=SIGNED_IN)


@router.get("/projects/directory")
def project_directory(db: sqlite3.Connection = Db):
    """Every project's id and name, so a signed-in person can pick one to join. Nothing else."""
    from ...services.projects import list_projects

    return ok({"projects": [{"id": int(p["id"]), "name": str(p["name"])} for p in list_projects(db)]})


@router.post("/projects/{project_id}/join")
async def project_join(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.members import membership_out, request_join

    project = project_or_404(db, project_id)
    body, _ = await read_body(request)
    row = request_join(db, user_of(request), project_id, text(body, "note"))
    return ok({"membership": membership_out({**row, "project_name": project["name"]}),
               "notice": "Asked to join " + str(project["name"]) + ". The admin decides."}, 201)


@router.post("/projects/{project_id}/leave")
def project_leave(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.members import leave_project

    project = project_or_404(db, project_id)
    leave_project(db, int(user_of(request)["id"]), project_id)
    request.session.pop("project_id", None)
    return ok({"notice": "You left " + str(project["name"]) + "."})


@router.get("/projects/{project_id}/members")
def project_members(project_id: int, request: Request, db: sqlite3.Connection = Db):
    """The approved owners and members. Anyone in the project can see who else is."""
    from ...services.members import list_members

    require_project_member(db, request, project_id)
    return ok({"project_id": project_id, "members": list_members(db, project_id)})


@router.put("/projects/{project_id}/members/{user_id}")
async def project_member_role(project_id: int, user_id: int, request: Request, db: sqlite3.Connection = Db,
                              admin: dict = AdminUser):
    from ...services.members import list_members, set_member_role

    project_or_404(db, project_id)
    body, _ = await read_body(request)
    role = text(body, "role")
    set_member_role(db, project_id, user_id, role)
    return ok({"members": list_members(db, project_id), "notice": "Saved the role."})


@router.delete("/projects/{project_id}/members/{user_id}")
def project_member_remove(project_id: int, user_id: int, db: sqlite3.Connection = Db, admin: dict = AdminUser):
    from ...services.members import list_members, remove_member

    project_or_404(db, project_id)
    remove_member(db, project_id, user_id, int(admin["id"]))
    return ok({"members": list_members(db, project_id), "notice": "Removed them from the project."})


# --- the admin's inbox -------------------------------------------------------------------------------

@router.get("/admin/requests")
def admin_requests(db: sqlite3.Connection = Db, admin: dict = AdminUser):
    from ...services.members import pending_requests

    return ok({"requests": pending_requests(db)})


async def _decide(request_id: int, approve: bool, request: Request, db: sqlite3.Connection, admin: dict):
    from ...services.members import decide_request

    body, _ = await read_body(request)
    decide_request(db, request_id, approve, int(admin["id"]), text(body, "note"))
    return ok({"id": request_id, "notice": "Approved the request." if approve else "Rejected the request."})


@router.post("/admin/requests/{request_id}/approve")
async def admin_request_approve(request_id: int, request: Request, db: sqlite3.Connection = Db, admin: dict = AdminUser):
    return await _decide(request_id, True, request, db, admin)


@router.post("/admin/requests/{request_id}/reject")
async def admin_request_reject(request_id: int, request: Request, db: sqlite3.Connection = Db, admin: dict = AdminUser):
    return await _decide(request_id, False, request, db, admin)
