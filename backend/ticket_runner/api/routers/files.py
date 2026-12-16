"""Download an attachment (file.php). Login only; uploads and removal are in tickets.py."""

from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from ..deps import ApiError, Db, attachments_dir, require_user

router = APIRouter(prefix="/api/files", tags=["files"], dependencies=[Depends(require_user)])


@router.get("/{file_id}")
def file_download(file_id: int, db: sqlite3.Connection = Db):
    from ...services.tickets import attachment_is_image, find_attachment

    row = find_attachment(db, file_id, attachments_dir()) if file_id > 0 else None
    if row is None:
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
