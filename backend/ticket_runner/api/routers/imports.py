"""Import a work items JSON file (the Import dialog of index.php; check-only like bin/import.php --check)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile

from ... import php
from ..deps import SIGNED_IN, ApiError, Db, confirmed, ok, require_project_member, user_of, via_bearer
from .proposals import send_proposal

router = APIRouter(prefix="/api/projects", tags=["imports"], dependencies=SIGNED_IN)

MAX_BYTES = 4 * 1024 * 1024


@router.post("/{project_id}/import")
async def import_items(project_id: int, request: Request, check: str = "", db: sqlite3.Connection = Db):
    """multipart/form-data with the file in "work_items". check=1 (query or form field) only validates."""
    from ...services.workitems import import_summary, import_work_items, parse_work_items_json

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
        items = len(doc["work_items"])
        epics = len(php.values(php.get(doc, "epics", [])))
        return ok({"checked": True, "work_items": items, "epics": epics,
                   "notice": "OK: " + str(items) + " work items, " + str(epics) + " epics. Nothing imported."})
    if role == "member":
        return send_proposal(db, request, project, "import", "", {"document": doc}, extra)
    try:
        result = import_work_items(db, doc, project_id)
    except sqlite3.Error:
        raise ApiError(500, "Could not save the work items.") from None
    from ...services.events import log_event

    log_event(db, project_id, "", user_of(request), "import",
              {"created": len(result.get("created", [])), "updated": len(result.get("updated", [])),
               "via": "agent" if via_bearer(request) else "web"})
    return ok({"checked": False, "result": result, "notice": import_summary(result)})
