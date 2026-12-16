"""Request bodies: JSON or multipart, turned into the PHP $_POST / $_FILES shapes the services expect."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import Request
from starlette.datastructures import UploadFile

from .deps import ApiError

UPLOAD_ERR_OK = 0
UPLOAD_ERR_NO_FILE = 4


async def read_body(request: Request) -> tuple[dict[str, Any], list[UploadFile]]:
    """(fields, files). JSON bodies give their object. A multipart body gives its fields, PHP style
    (a name ending in [] is a list), or the JSON object in a field named "data"; files come from
    "files" / "files[]"."""
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/form-data") or ctype.startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        fields: dict[str, Any] = {}
        files: list[UploadFile] = []
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                if name in ("files", "files[]") and (value.filename or "") != "":
                    files.append(value)
                continue
            if name.endswith("[]"):
                fields.setdefault(name[:-2], []).append(value)
            else:
                fields[name] = value
        if "data" in fields and isinstance(fields["data"], str):
            try:
                data = json.loads(fields.pop("data"))
            except ValueError:
                raise ApiError(400, "The data field is not valid JSON.") from None
            if not isinstance(data, dict):
                raise ApiError(400, "The data field must be a JSON object.")
            fields = {**fields, **data}
        return fields, files
    raw = await request.body()
    if raw.strip() == b"":
        return {}, []
    try:
        data = json.loads(raw)
    except ValueError:
        raise ApiError(400, "The body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise ApiError(400, "The body must be a JSON object.")
    return data, []


def text(fields: dict, name: str, default: str = "") -> str:
    """(string) ($_POST[name] ?? default). Booleans become "1"/""; numbers their text."""
    value = fields.get(name, default)
    if value is None:
        return default
    if value is True:
        return "1"
    if value is False:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    raise ApiError(400, name + " must be text.")


def post_from_ticket_input(body: dict) -> dict:
    """The ticket form as the SPA sends it (the shape GET /api/tickets/{key} returns as "input": criteria and
    metrics as lists of rows) back to the posted names ticket_input_from_post() reads."""
    post = dict(body)
    criteria = body.get("criteria")
    if isinstance(criteria, list):
        for name, key in (("ac_id", "id"), ("ac_criterion", "criterion"), ("ac_verification", "verification"),
                          ("ac_threshold", "threshold"), ("ac_covers", "covers")):
            post[name] = [_cell(row, key) for row in criteria]
    metrics = body.get("metrics")
    if isinstance(metrics, list):
        for name, key in (("metric_name", "name"), ("metric_target", "target"), ("metric_how", "how")):
            post[name] = [_cell(row, key) for row in metrics]
    for name in list(post):
        value = post[name]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            post[name] = str(value)
        elif value is None:
            post[name] = ""
    return post


def _cell(row: Any, key: str) -> str:
    if not isinstance(row, dict):
        return ""
    value = row.get(key, "")
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return "" if value is None else str(value)


@contextmanager
def php_files(files: list[UploadFile]) -> Iterator[dict]:
    """Spool uploads to temp files and give the $_FILES['files'] entry save_uploaded_files() reads."""
    tmpdir = tempfile.mkdtemp(prefix="ticket-runner-upload-")
    try:
        entry: dict[str, list] = {"name": [], "tmp_name": [], "error": []}
        for i, upload in enumerate(files):
            path = os.path.join(tmpdir, str(i))
            with open(path, "wb") as out:
                upload.file.seek(0)
                shutil.copyfileobj(upload.file, out)
            entry["name"].append(upload.filename or "")
            entry["tmp_name"].append(path)
            entry["error"].append(UPLOAD_ERR_OK)
        yield entry
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
