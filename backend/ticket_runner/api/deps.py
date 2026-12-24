"""Shared pieces of the API: the database per request, the login and CSRF checks, errors, and the small
helpers the PHP pages kept to themselves (current_project, chrome_hue, natural sort)."""

from __future__ import annotations

import json
import os
import re
import secrets
import psycopg
import zlib
from typing import Any, Iterator

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import coerce
from ..config import app_root, data_dir
from ..db import Connection, pooled_database

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class ApiError(HTTPException):
    """An error the client shows as text: {"error": message}."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(status_code=status, detail=message)


def _json_default(value: Any) -> Any:
    if value is coerce.EMPTY_OBJECT:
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

def get_db() -> Iterator[Connection]:
    """One connection per request from the process's pool (psycopg_pool); the first one migrates the database.
    Given back at the end of the request (rolled back by the pool if a transaction was left open)."""
    try:
        db = pooled_database()
    except (OSError, psycopg.Error, RuntimeError):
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


BEARER_PREFIX = "bearer "
OWNER_ONLY = "Only a project owner can do this."


def bearer_token(request: Request) -> str | None:
    """The token of an `Authorization: Bearer ...` header, or None when there is no bearer header."""
    header = request.headers.get("authorization", "")
    if header[:len(BEARER_PREFIX)].lower() != BEARER_PREFIX:
        return None
    return header[len(BEARER_PREFIX):].strip()


def session_user(db: Connection, request: Request) -> dict | None:
    """The signed-in user: the bearer token's user, else the cookie session's. Cached on the request.
    An unknown or revoked bearer token is a 401, even when a cookie is also sent."""
    if hasattr(request.state, "user"):
        return request.state.user
    from ..services.tokens import lookup_token
    from ..services.users import NOT_ALLOWED, may_sign_in, user_by_id

    token = bearer_token(request)
    user = None
    if token is not None:
        row = lookup_token(db, token, address=client_address(request))
        user = user_by_id(db, int(row["user_id"])) if row is not None else None
        if user is None:
            raise ApiError(401, "That API token is not valid. Run trun login again.")
        request.state.via_bearer = True
        request.state.token_id = int(row["id"])
    else:
        user_id = request.session.get("user_id")
        if isinstance(user_id, int) and user_id > 0:
            user = user_by_id(db, user_id)
    # Taken off the allowlist: signed out, and their trun tokens stop working.
    if user is not None and not may_sign_in(user):
        if token is not None:
            raise ApiError(401, NOT_ALLOWED.format(login=str(user.get("login") or "")))
        request.session.pop("user_id", None)
        user = None
    request.state.user = user
    return user


def via_bearer(request: Request) -> bool:
    return bool(getattr(request.state, "via_bearer", False))


def require_csrf(request: Request) -> None:
    """Every cookie request that changes something sends X-CSRF-Token matching the session token. A bearer
    request carries no cookie, so it needs none."""
    if request.method in SAFE_METHODS or bearer_token(request) is not None:
        return
    known = request.session.get("csrf", "")
    sent = request.headers.get("x-csrf-token", "")
    if not isinstance(known, str) or known == "" or not same(known, sent):
        raise ApiError(403, "The form expired. Try again.")


def current_user(request: Request, db: Connection = Db) -> dict:
    """The dependency of every signed-in route: the user (401 when signed out), then the CSRF check."""
    user = session_user(db, request)
    if user is None:
        raise ApiError(401, "Sign in first.")
    require_csrf(request)
    return user


CurrentUser = Depends(current_user)
SIGNED_IN = [CurrentUser]

BROWSER_ONLY = "Do this in the browser."


def require_web_session(request: Request, db: Connection = Db) -> dict:
    """The signed-in user, but only from a cookie session. A bearer token gets 403: some actions stay in the
    browser so a stolen or agent-held token cannot do them."""
    user = current_user(request, db)
    if via_bearer(request):
        raise ApiError(403, BROWSER_ONLY)
    return user


WebUser = Depends(require_web_session)


def require_admin(request: Request, db: Connection = Db) -> dict:
    from ..services.users import is_admin

    user = require_web_session(request, db)
    if not is_admin(user):
        raise ApiError(403, "Only the admin can do this.")
    return user


AdminUser = Depends(require_admin)


def user_of(request: Request) -> dict:
    """The user current_user put on the request (routers depend on it at the router level)."""
    user = getattr(request.state, "user", None)
    if user is None:
        raise ApiError(401, "Sign in first.")
    return user


def project_role(db: Connection, user: dict | None, project_id: int) -> str | None:
    """'admin', 'owner', 'member', or None (cannot see the project)."""
    from ..services.members import project_role as role_of

    return role_of(db, user, project_id)


def require_project_member(db: Connection, request: Request, project_id: int, remember: bool = False) -> tuple[dict, str]:
    """(project, role) for a project the user can see. Someone outside the project gets the same 404 as for
    a project that does not exist. remember=True makes it the session's current project."""
    role = project_role(db, user_of(request), project_id) if project_id > 0 else None
    if role is None:
        raise ApiError(404, "That project does not exist.")
    project = project_or_404(db, project_id, request.session if remember and not via_bearer(request) else None)
    return project, role


def require_project_owner(db: Connection, request: Request, project_id: int, remember: bool = False) -> tuple[dict, str]:
    """(project, role) when the user may change the project: an owner or the admin. A member gets 403."""
    project, role = require_project_member(db, request, project_id, remember)
    if role not in ("owner", "admin"):
        raise ApiError(403, OWNER_ONLY)
    return project, role


def can_write(role: str | None) -> bool:
    return role in ("owner", "admin")


def writes_as_proposal(db: Connection, request: Request, project: dict, role: str) -> bool:
    """A member's ticket or requirement write is a proposal. So is an owner's (or the admin's) when it comes
    from a token, the project has more than one approved member, and the project has not turned that off."""
    if role == "member":
        return True
    if not via_bearer(request):
        return False
    from ..services.members import approved_count
    from ..services.projects import project_agents_direct

    if project_agents_direct(project):
        return False
    return approved_count(db, int(project["id"])) > 1


# --- the runner -------------------------------------------------------------------------------------

def reconcile(db: Connection) -> str:
    """reconcile_runner(), as the board does on every load: settles stopping projects. Returns the problem to
    show, if any (projects are on but the worker is not running)."""
    from ..services.runner import reconcile_runner

    try:
        reconcile_runner(db)
    except RuntimeError as e:
        return str(e)
    return ""


# --- projects ---------------------------------------------------------------------------------------

def current_project(db: Connection, session: dict, requested: int = 0, user: dict | None = None) -> dict | None:
    """projects.php current_project(): the requested project, else the session's, else the first one.
    With a user, only the projects that user can see count."""
    from ..services.projects import list_projects

    projects = visible_projects(db, user) if user is not None else list_projects(db)
    if not projects:
        return None
    if requested < 1:
        requested = coerce.to_int(session.get("project_id", 0))
    for project in projects:
        if int(project["id"]) == requested:
            session["project_id"] = int(project["id"])
            return project
    session["project_id"] = int(projects[0]["id"])
    return projects[0]


def visible_projects(db: Connection, user: dict) -> list[dict]:
    """Every project for the admin; the approved projects for anyone else."""
    from ..services.members import visible_project_ids
    from ..services.projects import list_projects

    ids = visible_project_ids(db, user)
    return [p for p in list_projects(db) if ids is None or int(p["id"]) in ids]


def project_or_404(db: Connection, project_id: int, session: dict | None = None) -> dict:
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


# --- the client's address ---------------------------------------------------------------------------

def trusted_proxies(raw: str | None = None) -> list:
    """TRUSTED_PROXIES: a comma list of IPs and CIDRs (the reverse proxies in front of the app). Bad entries
    are ignored."""
    import ipaddress

    from ..config import env_value

    raw = env_value("TRUSTED_PROXIES", "") if raw is None else raw
    nets = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part == "":
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted(address: str, nets: list) -> bool:
    import ipaddress

    try:
        ip = ipaddress.ip_address(address.strip().strip("[]"))
    except ValueError:
        return False
    return any(ip.version == net.version and ip in net for net in nets)


def client_address(request: Request, proxies: list | None = None) -> str:
    """The address to rate-limit by. The socket's peer, unless the peer is a trusted proxy: then the right-most
    X-Forwarded-For entry that is not a trusted proxy (entries further left are whatever the client claimed).
    With no TRUSTED_PROXIES, X-Forwarded-For is never read."""
    peer = request.client.host if request.client else "?"
    nets = trusted_proxies() if proxies is None else proxies
    if not nets or not _is_trusted(peer, nets):
        return peer
    hops = [h.strip() for value in request.headers.getlist("x-forwarded-for") for h in value.split(",")]
    hops = [h for h in hops if h != ""]
    for hop in reversed(hops):
        if not _is_trusted(hop, nets):
            return hop
    return hops[0] if hops else peer


def confirmed(value: Any) -> bool:
    return value is True or value == "yes" or value == "1" or value == 1
