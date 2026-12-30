"""Projects: the side list, project.php (settings, documents, delete) and the board's runner controls."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request

from ...db import Connection
from ..deps import (
    SIGNED_IN,
    AdminUser,
    ApiError,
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
    require_web_session,
    runner_label,
    user_of,
)
from ..forms import read_body, text
from ..openapi import ADMIN, ANY, MEMBER, OWNER, SIGNED_IN_ERRORS, describe
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api/projects", tags=["projects"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


def project_out(project: dict, role: str | None = None) -> dict:
    """A project as the API shows it. role: the caller's role in it (admin, owner, member)."""
    from ...services.projects import (project_agents_direct, project_auto_approve, project_hidden, project_human_interview,
                                      project_parallel_limit, project_testing_branch)

    return {
        "id": int(project["id"]),
        "name": str(project["name"]),
        "directory": str(project.get("directory") or ""),
        "base_branch": str(project.get("base_branch") or ""),
        "checkout_skill": str(project.get("checkout_skill") or ""),
        "key_prefix": str(project.get("key_prefix") or ""),
        "cypress_directory": str(project.get("cypress_directory") or ""),
        "auto_approve": project_auto_approve(project),
        "agents_direct": project_agents_direct(project),
        "parallel": project_parallel_limit(project),
        "github_repo": str(project.get("github_repo") or ""),
        "installed": int(project.get("installation_id") or 0) > 0,
        "review_threshold": int(project.get("review_threshold") or 3),
        # False for projects with no UI: no design theme is asked for, and implement tickets never wait for one.
        "needs_design": int(project.get("design_skipped") or 0) == 0,
        "human_interview": project_human_interview(project),
        "hidden": project_hidden(project),
        "testing_branch": project_testing_branch(project),
        "runner": runner_label(project),
        "hue": chrome_hue(str(project["name"])),
        "initials": chrome_initials(str(project["name"])),
        "created_at": str(project.get("created_at") or ""),
        "updated_at": str(project.get("updated_at") or ""),
        "role": role,
        "can_edit": role in ("owner", "admin"),
        "can_propose": role == "member",
    }


def _flag(value: Any) -> bool:
    """A JSON true/false (or the form values yes/1/no/0)."""
    if isinstance(value, bool):
        return value
    if value in ("no", "0", 0, "false", None):
        return False
    return confirmed(value) or value == "true"


def _linked_repo(body: dict) -> tuple[str, int | None]:
    """(owner/name, installation id) for the github_repo field: '' unlinks. Raises RepoNotInstalled (400 with the
    install link) when the App is not installed on that repository."""
    from ...services.github_app import app_client, clean_github_repo
    from ...services.github_sync import check_repo_installed

    repo = clean_github_repo(text(body, "github_repo"))
    if repo == "":
        return "", None
    client = app_client()
    try:
        return repo, check_repo_installed(client, repo)
    finally:
        if client is not None:
            client.close()


def _check_settings(body: dict) -> None:
    """Raise ValueError (400) for a bad create field, with the services' own messages, before the GitHub check
    and before the project exists."""
    from ...services.github_sync import REVIEW_THRESHOLD_MAX
    from ...services.projects import clean_project_fields

    clean_project_fields(text(body, "name"), text(body, "directory"), text(body, "base_branch", "main"),
                         text(body, "checkout_skill"), text(body, "key_prefix", "T"), text(body, "cypress_directory"))
    if "parallel" in body and re.fullmatch(r"[1-8]", text(body, "parallel").strip()) is None:
        raise ValueError("Tickets at a time must be a whole number from 1 to 8.")
    if "review_threshold" in body:
        raw = text(body, "review_threshold").strip()
        if re.fullmatch(r"[0-9]{1,3}", raw) is None or not 1 <= int(raw) <= REVIEW_THRESHOLD_MAX:
            raise ValueError(f"The review threshold must be a whole number from 1 to {REVIEW_THRESHOLD_MAX}.")
    if _flag(body.get("human_interview")):
        from ...services.projects import clean_testing_branch
        branch = clean_testing_branch(text(body, "testing_branch"))
        if branch == "":
            raise ValueError("Set a testing branch when human interview is allowed.")


LEGACY_FIELDS = ("directory", "checkout_skill", "cypress_directory")


def _refuse_legacy(body: dict, project: dict) -> None:
    """The legacy fields point the server's own agent at a folder on the server: the admin's call only. A value
    sent unchanged (the settings form sends every field) is fine."""
    for field in LEGACY_FIELDS:
        if field in body and text(body, field) != str(project.get(field) or ""):
            raise ApiError(403, "Only the admin can set a checkout on the server (directory, checkout skill, "
                                "Cypress directory).")


def _require_push(repo: str, installation_id: int | None, user: dict) -> None:
    """A project is only linked by someone who can push to its repository (the admin is not asked)."""
    from ...services.repo_access import require_write

    if repo == "":
        raise ApiError(400, "Link the GitHub repository the project works on (owner/name). You need write access to it.")
    require_write(int(installation_id or 0), repo, str(user.get("login") or ""))


def _not_installed(e) -> object:
    return ok({"error": "The GitHub App is not installed on " + e.repo + ". Install it on GitHub, then check again.",
               "install_url": e.install_url, "github_repo": e.repo}, 400)


def _refresh_quietly(db: Connection, project_id: int) -> None:
    """Read ticket-runner.yml right after a repository is linked. A failure is stored on the project and shown
    on its GitHub panel; it never fails the save."""
    from ...services.github_app import GitHubAppError, app_client
    from ...services.project_config import refresh_project_config
    from ...services.projects import project_by_id

    project = project_by_id(db, project_id)
    client = app_client()
    if project is None or client is None or str(project.get("github_repo") or "") == "":
        return
    with client:
        try:
            refresh_project_config(db, project, client)
        except (GitHubAppError, ValueError):
            pass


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


def _with_pending(db: Connection, out: dict) -> dict:
    """The owner's badge: how many proposals wait in the project's inbox (None for a member)."""
    from ...services.proposals import pending_count

    out["pending_proposals"] = pending_count(db, out["id"]) if out["can_edit"] else None
    return out


@router.get("", summary="List your projects", response_model=s.ProjectListOut,
            description=describe(ANY, "Every project for the admin; the projects you are an approved member or owner of for "
                                      "anyone else. current_id is the session's current project."))
def projects_list(request: Request, db: Connection = Db):
    from ..deps import visible_projects

    user = user_of(request)
    current = current_project(db, request.session, 0, user)
    return ok({
        "projects": [_with_pending(db, project_out(p, project_role(db, user, int(p["id"])))) for p in visible_projects(db, user)],
        "current_id": int(current["id"]) if current else None,
    })


@router.post("", status_code=201, summary="Create a project", response_model=s.ProjectSaved,
             openapi_extra=json_body(s.ProjectCreateIn, form_too=True),
             responses={400: {"model": s.RepoNotInstalledOut,
                              "description": "Bad input. When the GitHub App is not installed on github_repo, the body "
                                             "also has install_url and github_repo."}},
             description=describe(ANY, """\
Create a project, usually for a GitHub repository: `{name, github_repo, base_branch?, key_prefix?, parallel?,
review_threshold?, auto_approve?}`. The creator becomes its first owner.

Anyone signed in may create one for a GitHub repository they can push to (checked through the App: 400 when they
cannot). Only the admin may create one without a repository, or with the legacy server-checkout fields.

github_repo is checked through the GitHub App before anything is created: when the App is not installed on the
repository the answer is 400 with `install_url`; when the App is not configured on this server a repository
cannot be linked (400) and the project can be created without one. After the link, the repository's
ticket-runner.yml is read (a problem there is shown on the project's GitHub panel and never fails the create).

directory, checkout_skill and cypress_directory are legacy (projects run by the server's own agent from a local
checkout); GitHub projects leave them out."""))
async def project_create(request: Request, db: Connection = Db):
    from ...services.github_sync import RepoNotInstalled, set_project_repo, set_review_threshold
    from ...services.members import add_owner
    from ...services.projects import create_project, project_by_id, set_project_auto_approve, set_project_parallel

    from ...services.users import is_admin

    require_web_session(request, db)
    user = user_of(request)
    admin = is_admin(user)
    body, _ = await read_body(request)
    if not admin:
        _refuse_legacy(body, {})
    _check_settings(body)  # before anything is created, so a bad value leaves no half-made project
    try:
        repo, installation_id = _linked_repo(body)
    except RepoNotInstalled as e:
        return _not_installed(e)
    if not admin:
        _require_push(repo, installation_id, user)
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
    add_owner(db, pid, int(user["id"]))
    if confirmed(body.get("auto_approve")):
        set_project_auto_approve(db, pid, True)
    if "parallel" in body:
        set_project_parallel(db, pid, text(body, "parallel"))
    if "review_threshold" in body:
        set_review_threshold(db, pid, text(body, "review_threshold"))
    if "needs_design" in body and not _flag(body.get("needs_design")):
        from ...services.design import set_design_skipped
        set_design_skipped(db, project_by_id(db, pid) or project, True, user)
    if _flag(body.get("human_interview")):
        from ...services.projects import set_project_human_interview
        set_project_human_interview(db, pid, True, text(body, "testing_branch"))
    if repo != "":
        set_project_repo(db, pid, repo, installation_id)
        _refresh_quietly(db, pid)
        from ...services.knowledge import consider_knowledge_ticket, set_knowledge_wanted
        from ...services.github_app import app_client

        wanted = True if "write_knowledge" not in body else _flag(body.get("write_knowledge"))
        set_knowledge_wanted(db, pid, wanted)
        if wanted:
            client = app_client()
            try:
                consider_knowledge_ticket(db, project_by_id(db, pid) or project, client)
            finally:
                if client is not None:
                    client.close()
    request.session["project_id"] = pid
    return ok({"project": project_out(project_by_id(db, pid) or project, "admin" if admin else "owner"), "notice": "Created " + str(project["name"]) + "."}, 201)


@router.get("/{project_id}", summary="Get a project", response_model=s.ProjectDetailOut,
            description=describe(MEMBER, "The project, your role in it, its skill and knowledge documents, and its style guide."))
def project_get(project_id: int, request: Request, db: Connection = Db):
    from ...services.project_export import is_default_document
    from ...services.projects import list_project_documents, project_style

    project, role = require_project_member(db, request, project_id, remember=True)
    docs = [
        {"id": int(d["id"]), "role": str(d["role"]), "title": str(d["title"]), "body": str(d["body"]),
         "updated_at": str(d.get("updated_at") or ""), "agents_read": False,
         "default": is_default_document(d), "can_move": not is_default_document(d)}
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


@router.put("/{project_id}", summary="Change a project's settings", response_model=s.ProjectSaved,
            openapi_extra=json_body(s.ProjectUpdateIn, form_too=True),
            responses={400: {"model": s.RepoNotInstalledOut, "description": "Bad input, or the App is not installed on the new github_repo."}},
            description=describe(OWNER, "A field left out keeps its stored value. A changed github_repo is checked "
                                        "through the GitHub App, as on create; an empty one unlinks the repository. "
                                        "hidden: true also turns the public board off."))
async def project_save(project_id: int, request: Request, db: Connection = Db):
    """Save the settings. A field left out keeps its stored value (cypress_directory, auto_approve, parallel,
    github_repo, review_threshold)."""
    from ...services.github_app import clean_github_repo
    from ...services.github_sync import RepoNotInstalled, set_project_repo, set_review_threshold
    from ...services.projects import (project_by_id, project_human_interview, project_testing_branch,
                                      set_project_agents_direct, set_project_auto_approve, set_project_human_interview,
                                      set_project_hidden, set_project_parallel, update_project)

    require_web_session(request, db)
    project, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    old_repo = str(project.get("github_repo") or "")
    repo_change = None
    # An unchanged repository is not checked again (the App may be down, or not configured on this server).
    if "github_repo" in body and clean_github_repo(text(body, "github_repo")).lower() != old_repo.lower():
        try:
            repo_change = _linked_repo(body)
        except RepoNotInstalled as e:
            return _not_installed(e)
        if role != "admin":
            if repo_change[0] == "":
                raise ApiError(403, "Only the admin can unlink a project's GitHub repository.")
            _require_push(repo_change[0], repo_change[1], user_of(request))
    if role != "admin":
        _refuse_legacy(body, project)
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
    if "hidden" in body:
        set_project_hidden(db, project_id, _flag(body.get("hidden")))
    if "auto_approve" in body:
        set_project_auto_approve(db, project_id, confirmed(body.get("auto_approve")))
    if "agents_direct" in body:
        set_project_agents_direct(db, project_id, _flag(body.get("agents_direct")))
    if "parallel" in body:
        set_project_parallel(db, project_id, text(body, "parallel", "1"))
    if "review_threshold" in body:
        set_review_threshold(db, project_id, text(body, "review_threshold"))
    if "needs_design" in body:
        needs = _flag(body.get("needs_design"))
        if needs != (int(project.get("design_skipped") or 0) == 0):
            from ...services.design import set_design_skipped
            set_design_skipped(db, project_by_id(db, project_id) or project, not needs, user_of(request))
    if "human_interview" in body:
        on = _flag(body.get("human_interview"))
        branch = text(body, "testing_branch") if "testing_branch" in body else str(project.get("testing_branch") or "")
        if on != project_human_interview(project) or (on and branch != project_testing_branch(project)):
            set_project_human_interview(db, project_id, on, branch if on else project_testing_branch(project))
    elif "testing_branch" in body and project_human_interview(project):
        set_project_human_interview(db, project_id, True, text(body, "testing_branch"))
    if repo_change is not None:
        set_project_repo(db, project_id, repo_change[0], repo_change[1])
        if old_repo == "" and repo_change[0] != "":
            from ...services.knowledge import consider_knowledge_ticket, set_knowledge_wanted
            from ...services.github_app import app_client

            set_knowledge_wanted(db, project_id, True)
            client = app_client()
            try:
                consider_knowledge_ticket(db, project_by_id(db, project_id) or project, client)
            finally:
                if client is not None:
                    client.close()
    saved = project_by_id(db, project_id) or project
    if str(saved.get("github_repo") or "") != "" and (
            repo_change is not None or str(saved.get("base_branch")) != str(project.get("base_branch"))):
        _refresh_quietly(db, project_id)
    return ok({"project": project_out(project_by_id(db, project_id) or project, role), "notice": "Saved the project."})


@router.delete("/{project_id}", summary="Delete a project",
               response_model=s.NoticeOut,
               description=describe(ADMIN, "Needs ?confirm=1. Refused (400) while the project has tickets."))
def project_delete(project_id: int, request: Request, confirm: str = "", db: Connection = Db,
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

@router.put("/{project_id}/parallel", summary="Set how many tickets run at once", response_model=s.ProjectOnly,
            openapi_extra=json_body(s.ParallelIn), description=describe(OWNER))
async def project_parallel_set(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id, set_project_parallel

    require_web_session(request, db)
    _, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    set_project_parallel(db, project_id, text(body, "parallel"))
    return ok({"project": project_out(project_by_id(db, project_id), role)})


@router.put("/{project_id}/auto-approve", summary="Turn auto-approve on or off", response_model=s.ProjectOnly,
            openapi_extra=json_body(s.AutoApproveIn), description=describe(OWNER))
async def project_auto_approve_set(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id, set_project_auto_approve

    require_web_session(request, db)
    _, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    set_project_auto_approve(db, project_id, confirmed(body.get("auto_approve")))
    return ok({"project": project_out(project_by_id(db, project_id), role)})


@router.put("/{project_id}/cypress-directory", summary="Set the Cypress tests directory (legacy)",
            response_model=s.ProjectOnly, openapi_extra=json_body(s.CypressIn), deprecated=True, description=describe(ADMIN))
async def project_cypress_set(project_id: int, request: Request, db: Connection = Db, admin: dict = AdminUser):
    from ...services.projects import project_by_id, update_project

    require_web_session(request, db)
    project, role = require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    update_project(db, project_id, str(project["name"]), str(project.get("directory") or ""),
                   str(project.get("base_branch") or "main"), str(project.get("checkout_skill") or ""),
                   str(project.get("key_prefix") or "T"), text(body, "cypress_directory"))
    return ok({"project": project_out(project_by_id(db, project_id), role)})


# --- runner ------------------------------------------------------------------------------------------

@router.post("/{project_id}/start", summary="Start the server's runner (legacy)", response_model=s.ProjectOnly,
             description=describe(OWNER, "Legacy projects only: the server's own agent works the board."))
def project_start(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.runner import start_project

    require_web_session(request, db)
    _, role = require_project_owner(db, request, project_id)
    start_project(db, project_id)
    return ok({"project": project_out(project_by_id(db, project_id), role)})


@router.post("/{project_id}/stop", summary="Stop the server's runner (legacy)", response_model=s.ProjectOnly,
             description=describe(OWNER))
def project_stop(project_id: int, request: Request, db: Connection = Db):
    from ...services.projects import project_by_id
    from ...services.runner import stop_project

    require_web_session(request, db)
    _, role = require_project_owner(db, request, project_id)
    stop_project(db, project_id)
    return ok({"project": project_out(project_by_id(db, project_id), role)})


# --- skills and knowledge documents --------------------------------------------------------------------

@router.post("/{project_id}/documents", status_code=201, summary="Add a skill or knowledge document",
             response_model=s.DocumentSaved, openapi_extra=json_body(s.DocumentIn), description=describe(OWNER))
async def document_add(project_id: int, request: Request, db: Connection = Db):
    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    raise ValueError("Instructions and knowledge live in the repository. Agents do not read documents saved here.")


@router.put("/{project_id}/documents/{doc_id}", summary="Change a document", response_model=s.DocumentSaved,
            openapi_extra=json_body(s.DocumentIn), description=describe(OWNER))
async def document_save(project_id: int, doc_id: int, request: Request, db: Connection = Db):
    from ...services.projects import save_project_document

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    body, _ = await read_body(request)
    saved = save_project_document(db, project_id, doc_id, text(body, "role"), text(body, "title"), text(body, "body"))
    return ok({"id": saved, "notice": "Saved the document."})


@router.delete("/{project_id}/documents/{doc_id}", summary="Delete a document", response_model=s.NoticeOut,
               description=describe(OWNER, "Needs ?confirm=1."))
def document_delete(project_id: int, doc_id: int, request: Request, confirm: str = "", db: Connection = Db):
    from ...services.projects import delete_project_document

    require_web_session(request, db)
    require_project_owner(db, request, project_id)
    if not confirmed(confirm):
        raise ValueError("Tick the box to delete the document.")
    delete_project_document(db, project_id, doc_id)
    return ok({"notice": "Deleted the document."})
