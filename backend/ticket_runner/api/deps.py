"""Shared pieces of the API: the database per request, the login and CSRF checks, errors, and the small
helpers the PHP pages kept to themselves (current_project, chrome_hue, natural sort)."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import zlib
from typing import Any, Iterator

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import php
from ..config import app_root, data_dir, env_value
from ..db import open_database

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class ApiError(HTTPException):
    """An error the client shows as text: {"error": message}."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(status_code=status, detail=message)


def _json_default(value: Any) -> Any:
    if value is php.EMPTY_OBJECT:
        return {}
    if isinstance(value, (set, tuple)):
        return list(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    raise TypeError(f"Cannot encode {type(value).__name__}")


class Json(JSONResponse):
    """JSON that also encodes the PHP empty object marker the services use."""

    def render(self, content: Any) -> bytes:
        return json.dumps(content, ensure_ascii=False, separators=(",", ":"), default=_json_default).encode("utf-8")


def ok(data: Any, status: int = 200) -> Json:
    return Json(data, status_code=status)


# --- database -------------------------------------------------------------------------------------

def get_db() -> Iterator[sqlite3.Connection]:
    """One connection per request, opened (and migrated) like the PHP open_database()."""
    try:
        db = open_database()
    except (OSError, sqlite3.Error, RuntimeError):
        raise ApiError(500, "This app is not configured.") from None
    try:
        yield db
    finally:
        db.close()


Db = Depends(get_db)


# --- session, login and CSRF ------------------------------------------------------------------------

def same(known: str, given: str) -> bool:
    """Constant-time compare that is false for different lengths (web.php same())."""
    known_b = known.encode("utf-8")
    given_b = given.encode("utf-8")
    if len(known_b) != len(given_b):
        return False
    return secrets.compare_digest(known_b, given_b)


def csrf_token(session: dict) -> str:
    token = session.get("csrf")
    if not isinstance(token, str) or token == "":
        token = secrets.token_hex(16)
        session["csrf"] = token
    return token


def configured_username() -> str | None:
    try:
        return env_value("APP_USERNAME")
    except RuntimeError:
        return None


def signed_in(session: dict) -> bool:
    username = configured_username()
    user = session.get("user")
    return username is not None and isinstance(user, str) and same(username, user)


def require_user(request: Request) -> None:
    if not signed_in(request.session):
        raise ApiError(401, "Sign in first.")


def require_csrf(request: Request) -> None:
    """Every request that changes something sends X-CSRF-Token matching the session token."""
    if request.method in SAFE_METHODS:
        return
    known = request.session.get("csrf", "")
    sent = request.headers.get("x-csrf-token", "")
    if not isinstance(known, str) or known == "" or not same(known, sent):
        raise ApiError(403, "The form expired. Try again.")


SIGNED_IN = [Depends(require_user), Depends(require_csrf)]


# --- the runner -------------------------------------------------------------------------------------

def reconcile(db: sqlite3.Connection) -> str:
    """reconcile_runner(), as the board does on every load: settles stopping projects. Returns the problem to
    show, if any (projects are on but the worker is not running)."""
    from ..services.runner import reconcile_runner

    try:
        reconcile_runner(db)
    except RuntimeError as e:
        return str(e)
    return ""


# --- projects ---------------------------------------------------------------------------------------

def current_project(db: sqlite3.Connection, session: dict, requested: int = 0) -> dict | None:
    """projects.php current_project(): the requested project, else the session's, else the first one."""
    from ..services.projects import list_projects

    projects = list_projects(db)
    if not projects:
        return None
    if requested < 1:
        requested = php.to_int(session.get("project_id", 0))
    for project in projects:
        if int(project["id"]) == requested:
            session["project_id"] = int(project["id"])
            return project
    session["project_id"] = int(projects[0]["id"])
    return projects[0]


def project_or_404(db: sqlite3.Connection, project_id: int, session: dict | None = None) -> dict:
    from ..services.projects import project_by_id

    project = project_by_id(db, project_id) if project_id > 0 else None
    if project is None:
        raise ApiError(404, "That project does not exist.")
    if session is not None:
        session["project_id"] = int(project["id"])
    return project


def chrome_hue(seed: str) -> int:
    return zlib.crc32(seed.encode("utf-8")) % 8


def chrome_initials(name: str) -> str:
    letters = ""
    for part in re.split(r"\s+", name.strip()):
        if part == "":
            continue
        letters += part[0].upper()
        if len(letters) >= 2:
            break
    return letters if letters != "" else "P"


def runner_label(project: dict) -> str:
    from ..services.projects import project_runner_on, project_runner_stopping

    if project_runner_on(project):
        return "on"
    if project_runner_stopping(project):
        return "stopping"
    return "off"


def natural_key(text: str) -> list:
    """strnatcasecmp order."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"(\d+)", text.lower()) if part != ""]


def attachments_dir() -> str:
    return data_dir() + "/attachments"


def frontend_dist() -> str:
    return os.path.join(app_root(), "frontend", "dist")


def confirmed(value: Any) -> bool:
    return value is True or value == "yes" or value == "1" or value == 1
