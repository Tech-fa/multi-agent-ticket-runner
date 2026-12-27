"""GitHub: the App webhook, the project's GitHub tab (repo, installation, ticket-runner.yml, skills), and the
export-to-repo files. The server only reads GitHub."""

from __future__ import annotations

import json
import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import Response

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, ok, require_project_member, require_project_owner, require_web_session
from ..openapi import ANY, MEMBER, OWNER, PUBLIC, PUBLIC_OP, SIGNED_IN_ERRORS, describe
from .. import schemas as s

webhook_router = APIRouter(prefix="/api/github", tags=["github"])
install_router = APIRouter(prefix="/api/github", tags=["github"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)
router = APIRouter(prefix="/api/projects", tags=["github"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


@webhook_router.post("/webhook", summary="GitHub App webhook", openapi_extra=PUBLIC_OP, description=describe(PUBLIC + " The X-Hub-Signature-256 HMAC proves GitHub sent it.", "Each delivery is handled once."))
async def github_webhook(request: Request, db: Connection = Db):
    """No login: the X-Hub-Signature-256 HMAC proves GitHub sent it. Each delivery is handled once."""
    from ...services.github_app import app_client
    from ...services.github_sync import forget_delivery, handle_event, record_delivery, verify_signature

    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    if secret == "":
        raise ApiError(503, "Webhooks are not configured (GITHUB_WEBHOOK_SECRET).")
    body = await request.body()
    if not verify_signature(secret, body, request.headers.get("x-hub-signature-256", "")):
        raise ApiError(401, "Bad signature.")
    event = request.headers.get("x-github-event", "")
    delivery = request.headers.get("x-github-delivery", "")
    try:
        payload = json.loads(body.decode("utf-8")) if body else {}
    except ValueError:
        raise ApiError(400, "The body is not JSON.") from None
    if delivery != "" and not record_delivery(db, delivery, event):
        return ok({"ok": True, "duplicate": True})
    client = app_client()
    try:
        result = handle_event(db, event, payload, client)
    except Exception:
        if delivery != "":
            forget_delivery(db, delivery)  # let GitHub's redelivery try again
        raise
    finally:
        if client is not None:
            client.close()
    return ok({"ok": True, "result": result})


@install_router.get("/install", summary="Check the GitHub App on a repository",
                    responses={400: {"model": s.RepoNotInstalledOut,
                                     "description": "Bad input, or the App is not installed on github_repo."}},
                    description=describe(ANY, "Whether the GitHub App is installed on github_repo (owner/name or a GitHub address). "
                                              "Not installed is 400 with install_url, the same as creating a project."))
def github_install_check(github_repo: str = ""):
    """Used by the New project page: Check again after installing the App, without creating the project."""
    from ...services.github_app import app_client, clean_github_repo, install_url
    from ...services.github_sync import RepoNotInstalled, check_repo_installed

    repo = clean_github_repo(github_repo)
    if repo == "":
        raise ValueError("Enter a GitHub repository as owner/name, or paste its GitHub address.")
    client = app_client()
    try:
        check_repo_installed(client, repo)
    except RepoNotInstalled as e:
        return ok({"error": "The GitHub App is not installed on " + e.repo + ". Install it on GitHub, then check again.",
                   "install_url": e.install_url, "github_repo": e.repo}, 400)
    finally:
        if client is not None:
            client.close()
    return ok({"github_repo": repo, "installed": True, "install_url": install_url()})


def github_view(db: Connection, project: dict) -> dict:
    from ...services.design import design_state
    from ...services.github_app import app_configured, install_url
    from ...services.project_config import project_skills
    from ...services.repo_access import app_may_write

    try:
        config = json.loads(project.get("config_json") or "") if project.get("config_json") else None
    except ValueError:
        config = None
    try:
        warnings = json.loads(project.get("config_warnings") or "[]")
    except ValueError:
        warnings = []
    try:
        from_file = json.loads(project.get("config_file_keys") or "[]")
    except ValueError:
        from_file = []
    if not isinstance(from_file, list):
        from_file = []
    missing_file = str(project.get("config_sha") or "") == "" and str(project.get("github_repo") or "") != ""
    return {
        "github_repo": str(project.get("github_repo") or ""),
        "app_configured": app_configured(),
        "installed": int(project.get("installation_id") or 0) > 0,
        "install_url": install_url(),
        "app_may_write": app_may_write(project),
        "default_branch": str(project.get("default_branch") or ""),
        "base_branch": str(project.get("base_branch") or ""),
        "config": {
            "sha": str(project.get("config_sha") or ""),
            "json": config,
            "error": str(project.get("config_error") or ""),
            "warnings": warnings if isinstance(warnings, list) else [],
            "checked_at": str(project.get("config_checked_at") or ""),
            "from_file": [str(k) for k in from_file],
            "defaults": missing_file and str(project.get("config_error") or "") == "",
        },
        "design": design_state(db, project),
        "skills": [{"path": s["path"], "kind": s["kind"], "size": int(s["size"]), "sha": s["sha"]}
                   for s in project_skills(db, int(project["id"]))],
        "knowledge": _knowledge_panel(db, project),
    }


def _knowledge_panel(db: Connection, project: dict) -> dict:
    from ...services.github_app import app_client
    from ...services.knowledge import knowledge_panel, retry_project_check
    from ...services.projects import project_by_id

    client = app_client()
    try:
        if client is not None:
            retry_project_check(db, project, client)
            project = project_by_id(db, int(project["id"])) or project
        return knowledge_panel(db, project, client)
    finally:
        if client is not None:
            client.close()


@router.get("/{project_id}/github", summary="A project's GitHub link and config", description=describe(MEMBER, "The repository, whether the App is installed, and the ticket-runner.yml read from it (or its errors)."))
def project_github(project_id: int, request: Request, db: Connection = Db):
    project, _ = require_project_member(db, request, project_id)
    return ok(github_view(db, project))


@router.get("/{project_id}/knowledge", summary="List a project's knowledge pages",
            description=describe(MEMBER, "Markdown pages under ticket-runner.yml knowledge: (default docs/knowledge/), read from the base branch."))
def project_knowledge_list(project_id: int, request: Request, db: Connection = Db):
    from ...services.knowledge import knowledge_view

    project, role = require_project_member(db, request, project_id)
    view = knowledge_view(db, project)
    panel = _knowledge_panel(db, project)
    view["missing_description"] = bool(panel["missing"])
    view["ticket_added"] = bool(panel["ticket_added"])
    view["can_add_ticket"] = bool(panel["can_add"]) and role in ("owner", "admin")
    return ok(view)


@router.get("/{project_id}/knowledge/{path:path}", summary="Read one knowledge page",
            description=describe(MEMBER, "The cached Markdown of one page. A path outside the knowledge folder is refused."))
def project_knowledge_get(project_id: int, path: str, request: Request, db: Connection = Db):
    from ...services.knowledge import cached_page, folder_of, knowledge_view, resolve_page_path

    project, _ = require_project_member(db, request, project_id)
    view = knowledge_view(db, project)
    folder = folder_of(view.get("folder") or "")
    resolved = resolve_page_path(path, folder)
    if resolved is None:
        raise ApiError(400, "That path is outside the knowledge folder.")
    page = cached_page(db, project_id, resolved)
    if page is None:
        raise ApiError(404, "That knowledge page is not in the cache.")
    return ok({"path": page["path"], "title": page["title"], "size": int(page["size"]), "sha": page["sha"],
               "content": page["content"], "fetched_at": page["fetched_at"],
               "commit": str(project.get("knowledge_commit") or "")})


@router.get("/{project_id}/skills/{path:path}", summary="Read a skill file from the repository", description=describe(MEMBER))
def project_skill_get(project_id: int, path: str, request: Request, db: Connection = Db):
    from ...services.project_config import project_skill

    require_project_member(db, request, project_id)
    skill = project_skill(db, project_id, path)
    if skill is None:
        raise ApiError(404, "That skill file is not in the cache.")
    return ok({"path": skill["path"], "kind": skill["kind"], "size": int(skill["size"]), "sha": skill["sha"],
               "content": skill["content"], "fetched_at": skill["fetched_at"]})


@router.post("/{project_id}/github/refresh", summary="Read ticket-runner.yml again", description=describe(OWNER))
def project_github_refresh(project_id: int, request: Request, db: Connection = Db):
    from ...services.github_app import app_client
    from ...services.project_config import refresh_project_config
    from ...services.projects import project_by_id

    project, _ = require_project_owner(db, request, project_id)
    if str(project.get("github_repo") or "") == "":
        raise ValueError("Set the project's GitHub repository first.")
    client = app_client()
    if client is None:
        raise ApiError(503, "The GitHub App is not configured on this server.")
    from ...services.knowledge import retry_project_check

    with client:
        result = refresh_project_config(db, project, client)
        retry_project_check(db, project_by_id(db, project_id) or project, client)
    view = github_view(db, project_by_id(db, project_id) or project)
    notice = "Read ticket-runner.yml and " + str(result["skills"]) + " skill file(s)." if result["ok"] else "Checked: " + result["error"]
    return ok({**view, "notice": notice})


@router.post("/{project_id}/knowledge-ticket", summary="Add the ticket that writes AGENTS.md and docs/knowledge",
             description=describe(OWNER, "Owners only. Adds the first knowledge ticket when the repository lacks AGENTS.md or docs/knowledge/. Never a second ticket."))
def project_knowledge_ticket(project_id: int, request: Request, db: Connection = Db):
    from ...services.github_app import app_client
    from ...services.knowledge import add_knowledge_ticket
    from ...services.projects import project_by_id

    require_web_session(request, db)
    project, _ = require_project_owner(db, request, project_id)
    client = app_client()
    if client is None:
        raise ApiError(503, "The GitHub App is not configured on this server.")
    try:
        with client:
            result = add_knowledge_ticket(db, project, client)
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    view = github_view(db, project_by_id(db, project_id) or project)
    return ok({**view, "key": result["key"], "notice": "Added " + result["key"] + "."})


@router.get("/{project_id}/export", summary="Files to add to the repository", description=describe(MEMBER, "{files: [{path, content}]}: a first ticket-runner.yml, skills and docs. ?format=zip for a zip."))
def project_export(project_id: int, request: Request, format: str = "", db: Connection = Db):
    """The files to add to the repository: {files: [{path, content}]}, or a zip with ?format=zip."""
    from ...services.project_export import export_files, export_zip

    project, _ = require_project_owner(db, request, project_id)
    files = export_files(db, project)
    if format == "zip":
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(project["name"])).strip("-") or "project"
        return Response(export_zip(files), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}-export.zip"'})
    return ok({"files": files})
