"""Download an attachment (file.php). For the members of the ticket's project; uploads and removal are in tickets.py."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, attachments_dir, project_role, user_of
from ..openapi import MEMBER, SIGNED_IN_ERRORS, describe

router = APIRouter(prefix="/api/files", tags=["files"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


@router.get("/{file_id}", summary="Download an attachment", description=describe(MEMBER + " (of the ticket's project)"))
def file_download(file_id: int, request: Request, db: Connection = Db):
    from ...db import fetch_value
    from ...services.tickets import attachment_is_image, find_attachment

    row = find_attachment(db, file_id, attachments_dir()) if file_id > 0 else None
    project_id = fetch_value(db, "SELECT project_id FROM tickets WHERE ticket_key = :k", {"k": row["ticket_key"]}) if row else None
    if row is None or project_id is None or project_role(db, user_of(request), int(project_id)) is None:
        raise ApiError(404, "Not found.")
    image = attachment_is_image(str(row["mime"]))
    mime = str(row["mime"]) if image else "application/octet-stream"
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", str(row["filename"])) or "file"
    return FileResponse(
        row["path"],
        media_type=mime,
        headers={
            "Content-Disposition": ("inline" if image else "attachment") + '; filename="' + ascii_name + '"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
