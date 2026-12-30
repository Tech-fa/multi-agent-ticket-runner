"""Public boards and view-only share links.

Answers are built from a short list of allowed fields. They never reuse ticket_out() or the signed-in
board payload, so a field added there later cannot leak here.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from .. import coerce
from ..db import Connection, fetch_one
from .projects import project_by_id
from .human_need import public_human_fields
from .tickets import board_column_key, list_tickets, order_column, ticket_columns
from .workitems import list_epics, ticket_dependencies, ticket_spec

UNAVAILABLE = "This board is not available."
SHARE_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{22,64}$")

PUBLIC_BOARD_FIELDS = ("name", "columns")
PUBLIC_COLUMN_FIELDS = ("name", "count", "tickets")
PUBLIC_TICKET_FIELDS = ("key", "title", "priority", "label", "action", "next", "progress", "pr_url")
PUBLIC_PROJECT_FIELDS = ("id", "name", "hue", "initials")

SHARE_BOARD_FIELDS = ("name", "columns")
SHARE_COLUMN_FIELDS = ("name", "count", "tickets")
SHARE_TICKET_CARD_FIELDS = ("key", "title", "priority", "label", "action", "next", "progress", "pr_url")
SHARE_TICKET_FIELDS = (
    "key", "title", "details", "status", "priority", "epic", "dependencies", "goal", "scope",
    "acceptance_criteria", "label", "action", "next", "progress", "pr_url",
)
SHARE_SCOPE_FIELDS = ("in", "out")
SHARE_CRITERION_FIELDS = ("id", "criterion", "verification", "threshold")


def new_share_code() -> str:
    """At least 128 bits from a secure generator, URL-safe."""
    return secrets.token_urlsafe(24)


def project_is_public(project: dict) -> bool:
    return int(project.get("public_board") or 0) == 1


def share_code_of(project: dict) -> str:
    return str(project.get("share_code") or "")


def public_project(db: Connection, project_id: int) -> dict | None:
    """The project when its board is public, else None. Missing and private look the same."""
    project = project_by_id(db, project_id) if project_id > 0 else None
    if project is None or not project_is_public(project):
        return None
    return project


def list_public_projects(db: Connection) -> list[dict]:
    """Public boards only: id, name, and the sidebar mark. Private projects stay off the list."""
    from .projects import list_projects

    return [p for p in list_projects(db) if project_is_public(p)]


def project_by_share_code(db: Connection, code: str) -> dict | None:
    if not isinstance(code, str) or SHARE_CODE_RE.fullmatch(code) is None:
        return None
    return fetch_one(db, "SELECT * FROM projects WHERE share_code = :c AND share_code <> ''", {"c": code})


def set_public_board(db: Connection, project_id: int, enabled: bool) -> None:
    """A hidden project cannot have a public board (checked in the UPDATE, so hiding it at the same time wins)."""
    cur = db.execute("UPDATE projects SET public_board = :v WHERE id = :id AND (:v = 0 OR hidden = 0)",
                     {"v": 1 if enabled else 0, "id": project_id})
    if cur.rowcount != 1:
        raise ValueError("A hidden project cannot have a public board. Stop hiding the project first.")


def create_share_link(db: Connection, project_id: int) -> str:
    """A new code. Replaces any previous one, which then stops working."""
    for _ in range(8):
        code = new_share_code()
        taken = fetch_one(db, "SELECT id FROM projects WHERE share_code = :c", {"c": code})
        if taken is None:
            db.execute("UPDATE projects SET share_code = :c WHERE id = :id", {"c": code, "id": project_id})
            return code
    raise RuntimeError("Could not make a share link.")


def clear_share_link(db: Connection, project_id: int) -> None:
    db.execute("UPDATE projects SET share_code = '' WHERE id = :id", {"id": project_id})


def public_project_out(project: dict, hue: int, initials: str) -> dict:
    """Sidebar fields for a public project. Nothing else."""
    return {
        "id": int(project["id"]),
        "name": str(project["name"]),
        "hue": hue,
        "initials": initials,
    }


def public_board_out(db: Connection, project: dict) -> dict:
    """Name, columns (name, count) and each ticket's key, title and priority. Nothing else."""
    columns = _columns(db, project, SHARE_TICKET_CARD_FIELDS)
    return {"name": str(project["name"]), "columns": columns}


def share_board_out(db: Connection, project: dict) -> dict:
    columns = _columns(db, project, SHARE_TICKET_CARD_FIELDS)
    return {"name": str(project["name"]), "columns": columns}


def share_ticket_out(db: Connection, project: dict, ticket: dict) -> dict:
    spec = ticket_spec(ticket) or {}
    epic_id = str(ticket.get("epic") or "")
    epics = list_epics(db, int(project["id"]))
    epic_row = epics.get(epic_id) if epic_id != "" else None
    epic_name = str(epic_row["name"]) if epic_row else epic_id
    scope = coerce.get(spec, "scope")
    scope_in = _string_list(coerce.get(scope, "in", []) if isinstance(scope, dict) else [])
    scope_out = _string_list(coerce.get(scope, "out", []) if isinstance(scope, dict) else [])
    criteria = []
    for ac in coerce.values(coerce.get(spec, "acceptance_criteria", []) or []):
        if isinstance(ac, dict):
            criteria.append({
                "id": str(ac.get("id") or ""),
                "criterion": str(ac.get("criterion") or ""),
                "verification": str(ac.get("verification") or ""),
                "threshold": str(ac.get("threshold") or ""),
            })
    return {
        "key": str(ticket["ticket_key"]),
        "title": str(ticket.get("summary") or ""),
        "details": str(ticket.get("description") or ""),
        "status": "Needs human" if board_column_key(ticket) == "need_help" else _status_label(ticket),
        "priority": str(ticket.get("priority") or ""),
        "epic": epic_name,
        "dependencies": ticket_dependencies(ticket),
        "goal": str(spec.get("goal") or "") if isinstance(spec.get("goal"), str) else "",
        "scope": {"in": scope_in, "out": scope_out},
        "acceptance_criteria": criteria,
        **public_human_fields(ticket),
    }


def sharing_out(project: dict, base: str) -> dict:
    pid = int(project["id"])
    public = project_is_public(project)
    code = share_code_of(project)
    origin = base.rstrip("/")
    return {
        "public_board": public,
        "public_url": (origin + "/projects/" + str(pid) + "/board") if public else "",
        "share_url": (origin + "/share/" + code) if code != "" else "",
    }


def _status_label(ticket: dict) -> str:
    columns = ticket_columns()
    key = board_column_key(ticket)
    return columns.get(key, str(ticket.get("status") or ""))


def _ticket_card(ticket: dict) -> dict:
    from .human_need import public_human_fields

    card = {
        "key": str(ticket["ticket_key"]),
        "title": str(ticket.get("summary") or ""),
        "priority": str(ticket.get("priority") or ""),
    }
    card.update(public_human_fields(ticket))
    return card


def _columns(db: Connection, project: dict, ticket_fields: tuple[str, ...]) -> list[dict]:
    del ticket_fields  # cards always use the same three fields
    grouped: dict[str, list[dict]] = {}
    for ticket in list_tickets(db, int(project["id"])):
        grouped.setdefault(board_column_key(ticket), []).append(ticket)
    out = []
    for status, label in ticket_columns().items():
        cards = [_ticket_card(t) for t in order_column(grouped.get(status, []), status)]
        out.append({"name": label, "count": len(cards), "tickets": cards})
    return out


def _string_list(value: Any) -> list[str]:
    return [str(item) for item in coerce.values(value or []) if str(item) != ""]
