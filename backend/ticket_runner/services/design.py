"""A project's design theme: one self-contained HTML page in the repository that is the reference for every UI change.

Where it lives: ticket-runner.yml `design:` (default docs/design.html). The server reads it from the base branch
through the GitHub App, with the config and the skills (project_config.refresh_project_config), and keeps a copy
in project_design_cache. The server never writes to the repository: a project gets its design from a design
ticket, which a member's agent implements in a pull request like any other ticket.

Setting it up (set_design): from a built-in starter theme (ticket_runner/design_themes/<id>.html), or from the
owner's description of the look, which the agent turns into the page. Either way the server creates one ticket
with kind 'design' at the top of the to-do column.

Gating: while a design ticket is open, and the repository has no design page and the owner did not skip it, no
other implement ticket of the project is handed out (design_gates, used by tickets.claim_next_ticket). Drafts,
reviews and merges still are.

States (design_state):
- ready: the design page is in the repository (or the design ticket is done and the copy is not read yet);
- skipped: the owner skipped it (a backend-only project);
- pending: a design ticket is open;
- missing: none of these.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock_project, transaction
from ..coerce import to_int, to_str, trim
from .evidence import text_length
from .events import log_event
from .project_config import DESIGN_DEFAULT_PATH
from .untrusted import wrap_untrusted

THEMES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "design_themes")
DESIGN_SUMMARY = "Design theme"
DESCRIPTION_MIN = 10
DESCRIPTION_MAX = 4000

# The starter themes, in the order the picker shows them. Each is design_themes/<id>.html.
THEMES: tuple[dict[str, str], ...] = (
    {"id": "clean-light", "name": "Clean light",
     "description": "White surfaces, crisp blue accent and neutral greys: a calm default for business apps."},
    {"id": "dark-dashboard", "name": "Dark dashboard",
     "description": "Deep slate background, teal accent and dense tables: for monitoring and data-heavy tools."},
    {"id": "warm-editorial", "name": "Warm editorial",
     "description": "Off-white paper, serif headings and a terracotta accent: for content and publishing sites."},
)

STATES = ("missing", "pending", "ready", "skipped")


class DesignTicketOpen(ValueError):
    """A design ticket of the project is still open (the API answers 409)."""


# --- the starter themes ---------------------------------------------------------------------------------

def theme_list() -> list[dict[str, str]]:
    return [{**t, "preview_url": "/api/design-themes/" + t["id"]} for t in THEMES]


def theme_by_id(theme_id: str) -> dict[str, str] | None:
    return next((t for t in THEMES if t["id"] == theme_id), None)


def theme_html(theme_id: str) -> str | None:
    """The starter file, or None for an unknown id."""
    if theme_by_id(theme_id) is None:
        return None
    with open(os.path.join(THEMES_DIR, theme_id + ".html"), encoding="utf-8") as fh:
        return fh.read()


# --- where it is and what state it is in ------------------------------------------------------------------

def design_path(project: dict) -> str:
    """config.design of the project's ticket-runner.yml, or the default."""
    try:
        data = json.loads(to_str(project.get("config_json") or ""))
    except ValueError:
        data = None
    path = data.get("design") if isinstance(data, dict) else None
    return str(path) if isinstance(path, str) and path != "" else DESIGN_DEFAULT_PATH


def cached_design(db: Connection, project_id: int, content: bool = False) -> dict | None:
    columns = "path, sha, size, fetched_at" + (", content" if content else "")
    return fetch_one(db, f"SELECT {columns} FROM project_design_cache WHERE project_id = :id", {"id": int(project_id)})


def design_ticket(db: Connection, project_id: int) -> dict | None:
    """The project's latest design ticket (open or done), or None."""
    return fetch_one(db, """SELECT ticket_key, status, summary FROM tickets WHERE project_id = :p AND kind = 'design'
                            ORDER BY id DESC LIMIT 1""", {"p": int(project_id)})


def open_design_ticket(db: Connection, project_id: int) -> dict | None:
    return fetch_one(db, """SELECT ticket_key, status FROM tickets WHERE project_id = :p AND kind = 'design'
                            AND status <> 'done' ORDER BY id DESC LIMIT 1""", {"p": int(project_id)})


def _request(project: dict) -> dict:
    try:
        data = json.loads(to_str(project.get("design_request") or ""))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def design_state(db: Connection, project: dict) -> dict[str, Any]:
    """{state, path, has_repo, skipped, ticket_key, ticket_status, html_url, sha, fetched_at, request}."""
    pid = int(project["id"])
    cached = cached_design(db, pid)
    ticket = design_ticket(db, pid)
    skipped = to_int(project.get("design_skipped") or 0) == 1
    if cached is not None or (ticket is not None and str(ticket["status"]) == "done"):
        state = "ready"
    elif skipped:
        state = "skipped"
    elif ticket is not None:
        state = "pending"
    else:
        state = "missing"
    request = _request(project)
    return {
        "state": state,
        "path": str(cached["path"]) if cached else design_path(project),
        "has_repo": to_str(project.get("github_repo") or "") != "",
        "skipped": skipped,
        "ticket_key": str(ticket["ticket_key"]) if ticket else None,
        "ticket_status": str(ticket["status"]) if ticket else None,
        "html_url": f"/api/projects/{pid}/design/page" if cached else None,
        "sha": str(cached["sha"]) if cached else "",
        "fetched_at": str(cached["fetched_at"]) if cached else "",
        "request": {k: request[k] for k in ("theme", "description") if k in request},
    }


def design_ready(db: Connection, project: dict) -> bool:
    return design_state(db, project)["state"] == "ready"


def design_gates(db: Connection, project_ids: list[int]) -> dict[int, str]:
    """{project id: the open design ticket's key} for each project whose other implement tickets wait for it: a
    design ticket is open, the repository has no design page, and the owner did not skip the design."""
    ids = sorted({int(p) for p in project_ids})
    if not ids:
        return {}
    holders = ", ".join(":p" + str(i) for i in range(len(ids)))
    params = {"p" + str(i): pid for i, pid in enumerate(ids)}
    rows = fetch_all(db, f"""SELECT t.project_id, t.ticket_key FROM tickets t JOIN projects p ON p.id = t.project_id
                             WHERE t.project_id IN ({holders}) AND t.kind = 'design' AND t.status <> 'done'
                               AND p.design_skipped = 0
                               AND NOT EXISTS (SELECT 1 FROM project_design_cache c WHERE c.project_id = t.project_id)
                             ORDER BY t.id""", params)
    return {int(r["project_id"]): str(r["ticket_key"]) for r in rows}


# --- setting it up ----------------------------------------------------------------------------------------

def clean_request(payload: Any) -> dict[str, str]:
    """{theme: id} or {description: text}, checked. Raises ValueError with the message for the person."""
    payload = payload if isinstance(payload, dict) else {}
    theme = trim(to_str(payload.get("theme") or ""))
    description = trim(to_str(payload.get("description") or "").replace("\r\n", "\n"))
    if (theme == "") == (description == ""):
        raise ValueError("Choose a starter theme or describe the look (one of them).")
    if theme != "":
        if theme_by_id(theme) is None:
            raise ValueError("Unknown theme '" + theme + "'. Choose one of " + ", ".join(t["id"] for t in THEMES) + ".")
        return {"theme": theme}
    if text_length(description) < DESCRIPTION_MIN:
        raise ValueError(f"Describe the look in at least {DESCRIPTION_MIN} characters.")
    if text_length(description) > DESCRIPTION_MAX:
        raise ValueError(f"The description must be {DESCRIPTION_MAX} characters or fewer.")
    return {"description": description}


def _ticket_description(path: str, request: dict[str, str]) -> str:
    if "theme" in request:
        theme = theme_by_id(request["theme"]) or {"name": request["theme"]}
        return (f"Add this project's design page, `{path}`, from the starter theme **{theme['name']}** "
                f"({request['theme']}). The brief holds the whole file: commit it as is, with only the project name "
                f"changed. Every later UI change follows it.")
    return (f"Write this project's design page, `{path}`: one self-contained HTML page that is the reference for every "
            f"later UI change. The look the owner wants:\n\n{request['description']}")


def set_design(db: Connection, project: dict, payload: Any, user: dict | None = None, log: bool = True) -> dict[str, str]:
    """Create the design ticket from a starter theme or a description. Returns {key}. The owner's direct path and an
    approved proposal (log=False: approve() logs it) both come here. DesignTicketOpen when one is already open."""
    from .tickets import create_todo_ticket

    request = clean_request(payload)
    pid = int(project["id"])
    if to_str(project.get("github_repo") or "") == "":
        raise ValueError("Set the project's GitHub repository first: the design page is a file in it.")
    path = design_path(project)
    with transaction(db):
        lock_project(db, pid)
        found = open_design_ticket(db, pid)
        if found is not None:
            raise DesignTicketOpen(str(found["ticket_key"]) + " (the design ticket) is still open. Finish or delete it first.")
        ticket = create_todo_ticket(db, DESIGN_SUMMARY, _ticket_description(path, request), str(project["key_prefix"]), pid)
        key = str(ticket["ticket_key"])
        top = fetch_value(db, "SELECT MIN(queue_order) FROM tickets WHERE project_id = :p AND status = 'todo'", {"p": pid})
        db.execute("UPDATE tickets SET kind = 'design', queue_order = :q WHERE ticket_key = :k",
                   {"q": min(to_int(top), 0) - 1 if top is not None else -1, "k": key})
        stored = {**request, "ticket": key, "at": now_iso()}
        db.execute("UPDATE projects SET design_skipped = 0, design_request = :r WHERE id = :id",
                   {"r": json.dumps(stored, ensure_ascii=False), "id": pid})
        if log:
            log_event(db, pid, key, user, "design_requested", {"kind": "theme" if "theme" in request else "description",
                                                               **({"theme": request["theme"]} if "theme" in request else {})})
    return {"key": key}


def set_design_skipped(db: Connection, project: dict, skipped: bool, user: dict | None = None) -> None:
    pid = int(project["id"])
    with transaction(db):
        lock_project(db, pid)
        db.execute("UPDATE projects SET design_skipped = :s WHERE id = :id", {"s": 1 if skipped else 0, "id": pid})
        log_event(db, pid, "", user, "design_skipped" if skipped else "design_unskipped", {})


# --- what the agents are told ------------------------------------------------------------------------------

DESIGN_SECTIONS = ("colour tokens as CSS custom properties (background, surface, text, muted text, border, accent, "
                   "success, warning, danger), the type scale, spacing, radii, buttons, inputs, tables, cards, navigation, "
                   "alerts, empty states, and one sample screen that puts them together")


def design_ticket_block(db: Connection, project: dict, ticket: dict) -> str:
    """The task of a design ticket's implement brief: the starter file to commit, or the owner's description."""
    path = design_path(project)
    request = _request(project)
    if request.get("ticket") not in (None, to_str(ticket.get("ticket_key"))):
        request = {}
    lines = ["## The design page", ""]
    yml = (f"- If `ticket-runner.yml` has no `design:` line, add `design: {path}` (create the file with `version: 1` "
           "and that line when it is missing).")
    theme = theme_html(request["theme"]) if "theme" in request else None
    if theme is not None:
        name = to_str(project.get("name"))
        lines += [
            f"Commit the starter theme below to `{path}` as it is. Change only the project name: replace the placeholder "
            f"`Project name` with `{name}`. Do not restyle it.",
            yml,
            "- Nothing else in the repository changes.",
            "",
            f"The file (`{request['theme']}.html`):",
            "",
            "~~~~html",
            theme.rstrip("\n"),
            "~~~~",
            "",
        ]
        return "\n".join(lines)
    description = to_str(request.get("description") or "") or to_str(ticket.get("description"))
    lines += [
        f"Write `{path}`: one self-contained HTML page that is this project's look. Every later UI change is built to match it.",
        "",
        "The look the owner described:",
        "",
        wrap_untrusted("ticket-text", "\n".join("> " + line if line else ">" for line in description.splitlines()),
                       author="the owner"),
        "",
        f"- It covers {DESIGN_SECTIONS}. Each part shows the real component with the class names or tokens to reuse.",
        "- Self-contained: CSS and any script inline. No external network assets: no fonts, images, stylesheets or "
        "scripts loaded over http(s); use system font stacks and inline SVG.",
        "- It works as a reference for future UI work: name each token and component so later tickets can copy them, "
        "and it reads well from 400px wide up.",
        "- If the repository already has UI, match the description first and keep what already works.",
        yml,
        "",
    ]
    return "\n".join(lines)


def implement_design_line(db: Connection, project: dict, ticket: dict) -> str:
    """The brief's design part: the task of a design ticket, one line when the project's design is ready, or ''."""
    if to_str(ticket.get("kind") or "") == "design":
        return design_ticket_block(db, project, ticket)
    state = design_state(db, project)
    if state["state"] != "ready":
        return ""
    path = state["path"]
    return (f"Design: `{path}`. It is this project's look. Read it before you build or change any UI, "
            "and make the UI match it.\n")


def review_design_line(db: Connection, project: dict, ticket: dict) -> str:
    if to_str(ticket.get("kind") or "") == "design":
        path = design_path(project)
        request = _request(project)
        if request.get("ticket") not in (None, to_str(ticket.get("ticket_key"))):
            request = {}
        what = ("it is the starter theme `" + request["theme"] + "` with only the project name changed"
                if "theme" in request else "it matches the look described above")
        return (f"This pull request adds the design page `{path}`. Check that {what}, that it is self-contained (no "
                f"http(s) fonts, images, stylesheets or scripts) and that it covers {DESIGN_SECTIONS}.\n")
    state = design_state(db, project)
    if state["state"] != "ready":
        return ""
    return f"If the pull request changes UI, check it matches `{state['path']}`.\n"
