"""GitHub: the App webhook, the project's GitHub tab (repo, installation, ticket-runner.yml, skills), and the
export-to-repo files. The server only reads GitHub."""

from __future__ import annotations

import json
import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import Response

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, ok, require_project_member, require_project_owner
from ..openapi import MEMBER, OWNER, PUBLIC, PUBLIC_OP, SIGNED_IN_ERRORS, describe

webhook_router = APIRouter(prefix="/api/github", tags=["github"])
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


def github_view(db: Connection, project: dict) -> dict:
    from ...services.design import design_state
    from ...services.github_app import app_configured, install_url
    from ...services.project_config import project_skills

    try:
        config = json.loads(project.get("config_json") or "") if project.get("config_json") else None
    except ValueError:
        config = None
    try:
        warnings = json.loads(project.get("config_warnings") or "[]")
    except ValueError:
        warnings = []
    return {
        "github_repo": str(project.get("github_repo") or ""),
        "app_configured": app_configured(),
        "installed": int(project.get("installation_id") or 0) > 0,
        "install_url": install_url(),
        "default_branch": str(project.get("default_branch") or ""),
        "base_branch": str(project.get("base_branch") or ""),
        "config": {
            "sha": str(project.get("config_sha") or ""),
            "json": config,
            "error": str(project.get("config_error") or ""),
            "warnings": warnings if isinstance(warnings, list) else [],
            "checked_at": str(project.get("config_checked_at") or ""),
        },
        "design": design_state(db, project),
        "skills": [{"path": s["path"], "kind": s["kind"], "size": int(s["size"]), "sha": s["sha"]}
                   for s in project_skills(db, int(project["id"]))],
    }


@router.get("/{project_id}/github", summary="A project's GitHub link and config", description=describe(MEMBER, "The repository, whether the App is installed, and the ticket-runner.yml read from it (or its errors)."))
def project_github(project_id: int, request: Request, db: Connection = Db):
    project, _ = require_project_member(db, request, project_id)
    return ok(github_view(db, project))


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
    with client:
        result = refresh_project_config(db, project, client)
    view = github_view(db, project_by_id(db, project_id) or project)
    notice = "Read ticket-runner.yml and " + str(result["skills"]) + " skill file(s)." if result["ok"] else "Checked: " + result["error"]
    return ok({**view, "notice": notice})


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
