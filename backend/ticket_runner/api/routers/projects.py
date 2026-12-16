"""Projects: the side list, project.php (settings, documents, delete) and the board's runner controls."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request

from ..deps import (
    SIGNED_IN,
    AdminUser,
    Db,
    chrome_hue,
    chrome_initials,
    confirmed,
    current_project,
    ok,
    project_or_404,
    project_role,
    require_project_member,
    require_project_owner,
    runner_label,
    user_of,
)
from ..forms import read_body, text

router = APIRouter(prefix="/api/projects", tags=["projects"], dependencies=SIGNED_IN)


def project_out(project: dict, role: str | None = None) -> dict:
    """A project as the API shows it. role: the caller's role in it (admin, owner, member)."""
    from ...services.projects import project_auto_approve, project_parallel_limit

    return {
        "id": int(project["id"]),
        "name": str(project["name"]),
        "directory": str(project.get("directory") or ""),
        "base_branch": str(project.get("base_branch") or ""),
        "checkout_skill": str(project.get("checkout_skill") or ""),
        "key_prefix": str(project.get("key_prefix") or ""),
        "cypress_directory": str(project.get("cypress_directory") or ""),
        "auto_approve": project_auto_approve(project),
        "parallel": project_parallel_limit(project),
        "runner": runner_label(project),
        "hue": chrome_hue(str(project["name"])),
        "initials": chrome_initials(str(project["name"])),
        "created_at": str(project.get("created_at") or ""),
        "updated_at": str(project.get("updated_at") or ""),
        "role": role,
        "can_edit": role in ("owner", "admin"),
    }


def checkouts(project: dict) -> list[dict]:
    """The directory lines of project.php: where pull requests go, or what is wrong with the checkout."""
    from ...services.forge import forge_checkout_problem, forge_kind, forge_label, forge_remote

    out = []
    for field, label in (("directory", "Project directory"), ("cypress_directory", "Cypress tests directory")):
        value = str(project.get(field) or "")
        if value == "":
            continue
        problem = forge_checkout_problem(value)
        out.append({
            "field": field,
            "label": label,
            "path": value,
            "problem": problem,
            "host": forge_label(forge_kind(forge_remote(value) or "")) if problem == "" else "",
        })
    return out


@router.get("")
def projects_list(request: Request, db: sqlite3.Connection = Db):
    from ..deps import visible_projects

    user = user_of(request)
    current = current_project(db, request.session, 0, user)
    return ok({
        "projects": [project_out(p, project_role(db, user, int(p["id"]))) for p in visible_projects(db, user)],
        "current_id": int(current["id"]) if current else None,
    })


@router.post("")
async def project_create(request: Request, db: sqlite3.Connection = Db, admin: dict = AdminUser):
    """Only the admin creates projects. The creator becomes the project's first owner."""
    from ...services.members import add_owner
    from ...services.projects import create_project, project_by_id, set_project_auto_approve, set_project_parallel

    body, _ = await read_body(request)
    project = create_project(
        db,
        text(body, "name"),
        text(body, "directory"),
        text(body, "base_branch", "main"),
        text(body, "checkout_skill"),
        text(body, "key_prefix", "T"),
        False,
        text(body, "cypress_directory"),
    )
    pid = int(project["id"])
    add_owner(db, pid, int(admin["id"]))
    if confirmed(body.get("auto_approve")):
        set_project_auto_approve(db, pid, True)
    if "parallel" in body:
        set_project_parallel(db, pid, text(body, "parallel"))
    request.session["project_id"] = pid
    return ok({"project": project_out(project_by_id(db, pid) or project, "admin"), "notice": "Created " + str(project["name"]) + "."}, 201)


@router.get("/{project_id}")
def project_get(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import list_project_documents, project_style

    project, role = require_project_member(db, request, project_id, remember=True)
    docs = [
        {"id": int(d["id"]), "role": str(d["role"]), "title": str(d["title"]), "body": str(d["body"]),
         "updated_at": str(d.get("updated_at") or "")}
        for d in list_project_documents(db, project_id)
    ]
    style = project_style(db, project_id)
    return ok({
        "project": project_out(project, role),
        "checkouts": checkouts(project),
        "documents": docs,
        "style": style,
        "style_page_url": "/api/projects/" + str(project_id) + "/style-page" if style != "" else "",
    })


@router.put("/{project_id}")
async def project_save(project_id: int, request: Request, db: sqlite3.Connection = Db):
    """Save the settings. A field left out keeps its stored value (cypress_directory, auto_approve, parallel)."""
    from ...services.projects import project_by_id, set_project_auto_approve, set_project_parallel, update_project

    project, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    update_project(
        db,
        project_id,
        text(body, "name", str(project["name"])) if "name" in body else str(project["name"]),
        text(body, "directory") if "directory" in body else str(project.get("directory") or ""),
        text(body, "base_branch", "main") if "base_branch" in body else str(project.get("base_branch") or "main"),
        text(body, "checkout_skill") if "checkout_skill" in body else str(project.get("checkout_skill") or ""),
        text(body, "key_prefix", "T") if "key_prefix" in body else str(project.get("key_prefix") or "T"),
        text(body, "cypress_directory") if "cypress_directory" in body else None,
    )
    if "auto_approve" in body:
        set_project_auto_approve(db, project_id, confirmed(body.get("auto_approve")))
    if "parallel" in body:
        set_project_parallel(db, project_id, text(body, "parallel", "1"))
    return ok({"project": project_out(project_by_id(db, project_id) or project, role), "notice": "Saved the project."})


@router.delete("/{project_id}")
def project_delete(project_id: int, request: Request, confirm: str = "", db: sqlite3.Connection = Db,
                   admin: dict = AdminUser):
    """Only the admin deletes projects."""
    from ...services.members import delete_project_members
    from ...services.projects import delete_project

    project_or_404(db, project_id)
    if not confirmed(confirm):
        raise ValueError("Tick the box to delete the project.")
    delete_project(db, project_id)
    delete_project_members(db, project_id)
    request.session.pop("project_id", None)
    return ok({"notice": "Deleted the project."})


# --- settings the board changes in place -------------------------------------------------------------

@router.put("/{project_id}/parallel")
async def project_parallel_set(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import project_by_id, set_project_parallel

    _, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    set_project_parallel(db, project_id, text(body, "parallel"))
    return ok({"project": project_out(project_by_id(db, project_id), role)})


@router.put("/{project_id}/auto-approve")
async def project_auto_approve_set(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import project_by_id, set_project_auto_approve

    _, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    set_project_auto_approve(db, project_id, confirmed(body.get("auto_approve")))
    return ok({"project": project_out(project_by_id(db, project_id), role)})


@router.put("/{project_id}/cypress-directory")
async def project_cypress_set(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import project_by_id, update_project

    project, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    update_project(db, project_id, str(project["name"]), str(project.get("directory") or ""),
                   str(project.get("base_branch") or "main"), str(project.get("checkout_skill") or ""),
                   str(project.get("key_prefix") or "T"), text(body, "cypress_directory"))
    return ok({"project": project_out(project_by_id(db, project_id), role)})


# --- runner ------------------------------------------------------------------------------------------

@router.post("/{project_id}/start")
def project_start(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import project_by_id
    from ...services.runner import start_project

    _, role = require_project_owner(db, request, project_id)
    start_project(db, project_id)
    return ok({"project": project_out(project_by_id(db, project_id), role)})


@router.post("/{project_id}/stop")
def project_stop(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import project_by_id
    from ...services.runner import stop_project

    _, role = require_project_owner(db, request, project_id)
    stop_project(db, project_id)
    return ok({"project": project_out(project_by_id(db, project_id), role)})


# --- skills and knowledge documents --------------------------------------------------------------------

@router.post("/{project_id}/documents")
async def document_add(project_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import save_project_document

    require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    doc_id = save_project_document(db, project_id, 0, text(body, "role"), text(body, "title"), text(body, "body"))
    return ok({"id": doc_id, "notice": "Saved the document."}, 201)


@router.put("/{project_id}/documents/{doc_id}")
async def document_save(project_id: int, doc_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.projects import save_project_document

    require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    saved = save_project_document(db, project_id, doc_id, text(body, "role"), text(body, "title"), text(body, "body"))
    return ok({"id": saved, "notice": "Saved the document."})


@router.delete("/{project_id}/documents/{doc_id}")
def document_delete(project_id: int, doc_id: int, request: Request, confirm: str = "", db: sqlite3.Connection = Db):
    from ...services.projects import delete_project_document

    require_project_owner(db, request, project_id)
    if not confirmed(confirm):
        raise ValueError("Tick the box to delete the document.")
    delete_project_document(db, project_id, doc_id)
    return ok({"notice": "Deleted the document."})
