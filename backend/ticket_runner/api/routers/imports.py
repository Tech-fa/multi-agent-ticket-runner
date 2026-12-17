"""Import a work items JSON file (the Import dialog of index.php; check-only like bin/import.php --check), and
export a project's requirements or backlog as such a file."""

from __future__ import annotations

import psycopg

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from ...db import Connection
from ... import php
from ..deps import SIGNED_IN, ApiError, Db, confirmed, ok, require_project_member, user_of, via_bearer
from .proposals import send_proposal

router = APIRouter(prefix="/api/projects", tags=["imports"], dependencies=SIGNED_IN)

MAX_BYTES = 4 * 1024 * 1024


@router.post("/{project_id}/import")
async def import_items(project_id: int, request: Request, check: str = "", db: Connection = Db):
    """multipart/form-data with the file in "work_items". check=1 (query or form field) only validates."""
    from ...services.workitems import import_summary, import_work_items, parse_work_items_json, preview_import, requirement_counts_text

    project, role = require_project_member(db, request, project_id, remember=True)
    upload = None
    check_only = confirmed(check)
    extra: dict[str, str] = {}
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form(max_part_size=MAX_BYTES + 1)
        value = form.get("work_items")
        upload = value if isinstance(value, UploadFile) and (value.filename or "") != "" else None
        check_only = check_only or confirmed(form.get("check"))
        for name in ("reason", "from_ticket"):
            field = form.get(name)
            if isinstance(field, str):
                extra[name] = field
    if upload is None:
        raise ValueError("Choose a work items JSON file.")
    data = await upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("The work items file must be 4MB or smaller.")
    doc = parse_work_items_json(data.decode("utf-8", "replace"))
    if check_only:
        # The import runs and is rolled back, so the check shows exactly what would change.
        try:
            preview = preview_import(db, doc, project_id)
        except psycopg.Error:
            raise ApiError(500, "Could not check the work items.") from None
        items = len(php.values(php.get(doc, "work_items", [])))
        epics = 0 if preview.get("requirements_only") else len(php.values(php.get(doc, "epics", [])))
        changes = preview["requirements"]
        counts = {k: len(v) for k, v in changes.items()}
        if preview.get("requirements_only"):
            notice = "OK: requirements only. Requirements " + requirement_counts_text(changes) + ". Nothing imported."
        else:
            notice = ("OK: " + str(items) + " work items, " + str(epics) + " epics"
                      + (", requirements " + requirement_counts_text(changes) if any(counts.values()) else "")
                      + ". Nothing imported.")
        return ok({"checked": True, "work_items": items, "epics": epics, "requirements_only": bool(preview.get("requirements_only")),
                   "requirements": counts, "result": preview, "notice": notice})
    if role == "member":
        return send_proposal(db, request, project, "import", "", {"document": doc}, extra)
    try:
        result = import_work_items(db, doc, project_id)
    except psycopg.Error:
        raise ApiError(500, "Could not save the work items.") from None
    from ...services.events import log_event

    log_event(db, project_id, "", user_of(request), "import",
              {"created": len(result.get("created", [])), "updated": len(result.get("updated", [])),
               "requirements": {k: len(v) for k, v in result["requirements"].items()},
               "via": "agent" if via_bearer(request) else "web"})
    return ok({"checked": False, "result": result, "notice": import_summary(result)})


def _download(doc: dict, filename: str) -> Response:
    body = php.json_encode(doc, unescaped_slashes=True, unescaped_unicode=True, pretty=True) + "\n"
    return Response(body.encode("utf-8"), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="' + filename + '"', "Cache-Control": "no-store"})


@router.get("/{project_id}/export/requirements")
def export_requirements_file(project_id: int, request: Request, db: Connection = Db):
    """The requirement catalogue as a requirements-only work items file. Members."""
    from ...services.backlog_export import export_filename, export_requirements

    project, _ = require_project_member(db, request, project_id)
    doc = export_requirements(db, project_id)
    return _download(doc, export_filename(project, "requirements", doc["exported_from"]["exported_at"]))


@router.get("/{project_id}/export/backlog")
def export_backlog_file(project_id: int, request: Request, db: Connection = Db):
    """The whole backlog (meta, epics, requirements, work items) as a work items file. Members."""
    from ...services.backlog_export import export_backlog, export_filename

    project, _ = require_project_member(db, request, project_id)
    doc = export_backlog(db, project_id)
    return _download(doc, export_filename(project, "backlog", doc["exported_from"]["exported_at"]))
