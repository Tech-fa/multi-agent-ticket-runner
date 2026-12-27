"""The first ticket of a project: write AGENTS.md, CLAUDE.md and docs/knowledge/.

The layout lives in briefs/knowledge-layout.md. The ticket text is briefs/knowledge-code.md when the
repository has code, and briefs/knowledge-empty.md when it is empty or has only a README. trun export
and the docs read the same layout file.
"""

from __future__ import annotations

import os
from typing import Any

from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock_project, transaction
from ..coerce import to_int, to_str
from .briefs import BRIEFS_DIR, template as brief_template
from .github_app import GitHubAppError, split_repo

KNOWLEDGE_KIND = "knowledge"
AGENTS_FILE = "AGENTS.md"
KNOWLEDGE_DIR = "docs/knowledge"
README_NAMES = {"readme", "readme.md", "readme.txt", "readme.rst"}


def layout_text() -> str:
    """The layout every project uses, from the one template file."""
    path = os.path.join(BRIEFS_DIR, "knowledge-layout.md")
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip() + "\n"


def missing_files(has_agents: bool, has_knowledge: bool) -> list[str]:
    missing = []
    if not has_agents:
        missing.append("`AGENTS.md`")
    if not has_knowledge:
        missing.append("`docs/knowledge/`")
    return missing


def missing_note(has_agents: bool, has_knowledge: bool) -> str:
    """What the ticket says is missing, and what to keep."""
    missing = missing_files(has_agents, has_knowledge)
    if not missing:
        return ""
    if has_agents or has_knowledge:
        kept = []
        if has_agents:
            kept.append("`AGENTS.md`")
        if has_knowledge:
            kept.append("`docs/knowledge/`")
        return ("This repository is missing " + " and ".join(missing) + ". Keep "
                + " and ".join(kept) + " as it is, unless a statement there is no longer true.")
    return "This repository is missing " + " and ".join(missing) + "."


def ticket_summary(has_agents: bool, has_knowledge: bool) -> str:
    missing = missing_files(has_agents, has_knowledge)
    if missing == ["`AGENTS.md`"]:
        return "Write AGENTS.md"
    if missing == ["`docs/knowledge/`"]:
        return "Write docs/knowledge"
    return "Write AGENTS.md and docs/knowledge"


def ticket_description(empty: bool, has_agents: bool, has_knowledge: bool) -> str:
    name = "knowledge-empty" if empty else "knowledge-code"
    text = brief_template(name).safe_substitute({
        "layout": layout_text().rstrip(),
        "missing": missing_note(has_agents, has_knowledge),
    })
    return text.strip() + "\n"


def _is_readme(path: str) -> bool:
    base = path.rsplit("/", 1)[-1].lower()
    return "/" not in path and base in README_NAMES


def inspect_repository(client: Any, project: dict) -> dict[str, Any]:
    """Read the head of the base branch. {ok, empty, has_agents, has_knowledge, error}.

    ok is False when GitHub could not be read. An empty repository (no commits, or only a README)
    is ok with empty True.
    """
    repo = to_str(project.get("github_repo") or "")
    if repo == "" or client is None:
        return {"ok": False, "empty": False, "has_agents": False, "has_knowledge": False,
                "error": "GitHub could not be read."}
    owner, name = split_repo(repo)
    ref = to_str(project.get("base_branch") or "main") or "main"
    try:
        installation_id = to_int(project.get("installation_id") or 0)
        if installation_id < 1:
            found = client.find_installation(owner, name)
            if found is None:
                return {"ok": False, "empty": False, "has_agents": False, "has_knowledge": False,
                        "error": "The GitHub App is not installed on " + repo + "."}
            installation_id = int(found["id"])
        try:
            tree = client.tree(installation_id, owner, name, ref)
        except GitHubAppError as e:
            if e.status == 409 or "empty" in str(e).lower():
                return {"ok": True, "empty": True, "has_agents": False, "has_knowledge": False, "error": ""}
            raise
        blobs = [e["path"] for e in tree.get("entries") or [] if e.get("type") == "blob" and e.get("path")]
        if tree.get("truncated"):
            agents = client.file_contents(installation_id, owner, name, AGENTS_FILE, ref)
            folder = client.list_directory(installation_id, owner, name, KNOWLEDGE_DIR, ref)
            has_agents = agents is not None
            has_knowledge = folder is not None
        else:
            has_agents = AGENTS_FILE in blobs
            has_knowledge = any(p == KNOWLEDGE_DIR or p.startswith(KNOWLEDGE_DIR + "/") for p in blobs)
        empty = (not blobs) or all(_is_readme(p) for p in blobs)
        return {"ok": True, "empty": empty, "has_agents": has_agents, "has_knowledge": has_knowledge, "error": ""}
    except GitHubAppError as e:
        return {"ok": False, "empty": False, "has_agents": False, "has_knowledge": False,
                "error": "Could not read the repository through the GitHub App: " + str(e)}


def _project_row(db: Connection, project_id: int) -> dict | None:
    return fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": project_id})


def set_knowledge_wanted(db: Connection, project_id: int, wanted: bool) -> None:
    db.execute("UPDATE projects SET knowledge_wanted = :w, updated_at = :now WHERE id = :id",
               {"w": 1 if wanted else 0, "now": now_iso(), "id": project_id})


def mark_check_pending(db: Connection, project_id: int, pending: bool) -> None:
    db.execute("UPDATE projects SET knowledge_check_pending = :p WHERE id = :id",
               {"p": 1 if pending else 0, "id": project_id})


def _add_ticket(db: Connection, project: dict, empty: bool, has_agents: bool, has_knowledge: bool) -> str:
    from .tickets import create_todo_ticket

    pid = int(project["id"])
    ticket = create_todo_ticket(db, ticket_summary(has_agents, has_knowledge),
                                ticket_description(empty, has_agents, has_knowledge),
                                str(project["key_prefix"]), pid)
    key = str(ticket["ticket_key"])
    top = fetch_value(db, "SELECT MIN(queue_order) FROM tickets WHERE project_id = :p AND status = 'todo'", {"p": pid})
    db.execute("UPDATE tickets SET kind = :kind, queue_order = :q WHERE ticket_key = :k",
               {"kind": KNOWLEDGE_KIND, "q": min(to_int(top), 0) - 1 if top is not None else -1, "k": key})
    db.execute("""UPDATE projects SET knowledge_ticket_added = 1, knowledge_check_pending = 0, updated_at = :now
                  WHERE id = :id""", {"now": now_iso(), "id": pid})
    return key


def consider_knowledge_ticket(db: Connection, project: dict, client: Any, *, force: bool = False) -> dict[str, Any]:
    """Add the first knowledge ticket when the files are missing.

    force: the owner's button, even when the create box was unticked.
    Returns {added, key, pending, skipped, error, has_agents, has_knowledge}.
    """
    pid = int(project["id"])
    with transaction(db):
        lock_project(db, pid)
        fresh = _project_row(db, pid) or project
        if to_str(fresh.get("github_repo") or "") == "":
            return {"added": False, "key": "", "pending": False, "skipped": "no repository",
                    "error": "", "has_agents": False, "has_knowledge": False}
        if to_int(fresh.get("knowledge_ticket_added") or 0) == 1:
            mark_check_pending(db, pid, False)
            return {"added": False, "key": "", "pending": False, "skipped": "already added",
                    "error": "", "has_agents": False, "has_knowledge": False}
        wanted = force or to_int(fresh.get("knowledge_wanted") or 0) == 1
        if not wanted:
            mark_check_pending(db, pid, False)
            return {"added": False, "key": "", "pending": False, "skipped": "not wanted",
                    "error": "", "has_agents": False, "has_knowledge": False}

    seen = inspect_repository(client, fresh)
    if not seen["ok"]:
        mark_check_pending(db, pid, True)
        return {"added": False, "key": "", "pending": True, "skipped": "",
                "error": seen["error"], "has_agents": False, "has_knowledge": False}

    with transaction(db):
        lock_project(db, pid)
        fresh = _project_row(db, pid) or fresh
        if to_int(fresh.get("knowledge_ticket_added") or 0) == 1:
            mark_check_pending(db, pid, False)
            return {"added": False, "key": "", "pending": False, "skipped": "already added",
                    "error": "", **{k: seen[k] for k in ("has_agents", "has_knowledge")}}
        if seen["has_agents"] and seen["has_knowledge"]:
            mark_check_pending(db, pid, False)
            return {"added": False, "key": "", "pending": False, "skipped": "files present",
                    "error": "", "has_agents": True, "has_knowledge": True}
        key = _add_ticket(db, fresh, bool(seen["empty"]), bool(seen["has_agents"]), bool(seen["has_knowledge"]))
        return {"added": True, "key": key, "pending": False, "skipped": "",
                "error": "", "has_agents": seen["has_agents"], "has_knowledge": seen["has_knowledge"]}


def add_knowledge_ticket(db: Connection, project: dict, client: Any) -> dict[str, Any]:
    """The owner's button. Raises ValueError when the ticket cannot be added."""
    result = consider_knowledge_ticket(db, project, client, force=True)
    if result["added"]:
        return result
    if result["skipped"] == "already added":
        raise ValueError("This project already had a ticket to write down how it works.")
    if result["skipped"] == "files present":
        raise ValueError("This repository already has AGENTS.md and docs/knowledge/.")
    if result["skipped"] == "no repository":
        raise ValueError("Set the project's GitHub repository first.")
    if result["pending"]:
        raise ValueError(result["error"] or "Could not read the repository through the GitHub App.")
    raise ValueError("Could not add the ticket.")


def retry_pending_checks(db: Connection, client: Any) -> int:
    """When GitHub can be read again, finish the checks that waited. Returns how many tickets were added."""
    if client is None:
        return 0
    added = 0
    rows = fetch_all(db, """SELECT * FROM projects WHERE github_repo <> '' AND knowledge_check_pending = 1
                            AND knowledge_ticket_added = 0 AND knowledge_wanted = 1 ORDER BY id""")
    for project in rows:
        result = consider_knowledge_ticket(db, project, client)
        if result["added"]:
            added += 1
    return added


def retry_project_check(db: Connection, project: dict, client: Any) -> dict[str, Any] | None:
    """Retry one project's pending check, or run it when a repository was just linked."""
    if to_str(project.get("github_repo") or "") == "":
        return None
    if to_int(project.get("knowledge_ticket_added") or 0) == 1:
        return None
    if to_int(project.get("knowledge_wanted") or 0) != 1 and to_int(project.get("knowledge_check_pending") or 0) != 1:
        return None
    return consider_knowledge_ticket(db, project, client)


def knowledge_panel(db: Connection, project: dict, client: Any) -> dict[str, Any]:
    """What the GitHub panel shows about AGENTS.md and docs/knowledge/."""
    added = to_int(project.get("knowledge_ticket_added") or 0) == 1
    pending = to_int(project.get("knowledge_check_pending") or 0) == 1
    empty = {"missing": False, "has_agents": False, "has_knowledge": False, "ticket_added": added,
             "pending": pending, "can_add": False}
    if to_str(project.get("github_repo") or "") == "":
        return empty
    seen = inspect_repository(client, project)
    if not seen["ok"]:
        return {**empty, "pending": True}
    missing = not (seen["has_agents"] and seen["has_knowledge"])
    return {
        "missing": missing,
        "has_agents": bool(seen["has_agents"]),
        "has_knowledge": bool(seen["has_knowledge"]),
        "ticket_added": added,
        "pending": False,
        "can_add": missing and not added,
    }
