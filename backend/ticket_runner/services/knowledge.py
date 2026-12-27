"""Project knowledge: the Markdown pages the board shows, and the first ticket that writes them.

Pages live under ticket-runner.yml `knowledge:` (default docs/knowledge/). The server reads them at
the head of the base branch with the config and the skills, keeps a copy in project_knowledge_cache,
and shows them on the board. Only .md files inside the folder are kept. Limits: 50 files, 200 KB
each. README.md sets the order and titles of the list when it is there.

When a repository lacks AGENTS.md or docs/knowledge/, the server can add a first ticket that writes
them. The layout lives in briefs/knowledge-layout.md. The ticket text is briefs/knowledge-code.md
when the repository has code, and briefs/knowledge-empty.md when it is empty or has only a README.
trun export and the docs read the same layout file.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
from typing import Any
from urllib.parse import unquote

from ..coerce import to_int, to_str
from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock_project, transaction
from .briefs import BRIEFS_DIR, template as brief_template
from .github_app import GitHubAppError, split_repo

KNOWLEDGE_DEFAULT = "docs/knowledge/"
KNOWLEDGE_MAX_FILES = 50
KNOWLEDGE_MAX_BYTES = 200 * 1024
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_HEADING = re.compile(r"^#\s+(.+)$", re.M)


def folder_of(path: Any) -> str:
    """The knowledge folder with a trailing slash, or '' when knowledge is off."""
    if path is False or path is None:
        return ""
    folder = str(path).strip()
    if folder == "" or folder.lower() == "false":
        return ""
    if folder.lower().endswith(".md"):
        parent = folder.rsplit("/", 1)[0] if "/" in folder else ""
        return (parent + "/") if parent else ""
    return folder if folder.endswith("/") else folder + "/"


def inside_folder(path: str, folder: str) -> bool:
    """True when path is a relative .md file inside folder, with no .. and no absolute path."""
    if not isinstance(path, str):
        return False
    cleaned = path.strip().lstrip("/")
    if cleaned == "" or ".." in cleaned.split("/") or cleaned.startswith("/"):
        return False
    folder = folder_of(folder)
    return cleaned.startswith(folder) and cleaned.lower().endswith(".md") and cleaned != folder.rstrip("/")


def resolve_page_path(raw: str, folder: str) -> str | None:
    """A request path as a repository path inside the knowledge folder, or None when it is outside."""
    folder = folder_of(folder)
    text = unquote(raw or "").strip().lstrip("/")
    if text == "":
        return None
    if "/" not in text:
        text = folder + text
    if not inside_folder(text, folder):
        return None
    return text


def page_title(content: str, path: str) -> str:
    match = _HEADING.search(content or "")
    if match:
        return match.group(1).strip()
    name = path.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def readme_order(content: str, folder: str) -> list[tuple[str, str]]:
    """[(path, title)] from Markdown links in README.md, in the order they appear. Links out of the folder
    and non-.md targets are skipped."""
    folder = folder_of(folder)
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for title, href in _MD_LINK.findall(content or ""):
        target = href.strip().split()[0].strip("<>")
        if target == "" or "://" in target or target.startswith("#") or target.startswith("mailto:"):
            continue
        target = unquote(target.split("#", 1)[0].split("?", 1)[0])
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(folder + target)
        if path.startswith("../") or path == "..":
            continue
        if not inside_folder(path, folder) or path in seen:
            continue
        seen.add(path)
        label = title.strip() or page_title("", path)
        out.append((path, label))
    return out


def order_pages(pages: list[dict], folder: str) -> list[dict]:
    """README.md first (when present), then pages in README order, then the rest by path."""
    folder = folder_of(folder)
    by_path = {p["path"]: p for p in pages}
    readme_path = folder + "README.md"
    ordered: list[dict] = []
    used: set[str] = set()
    readme = by_path.get(readme_path)
    if readme is None:
        for path, page in by_path.items():
            if path.lower() == readme_path.lower():
                readme = page
                readme_path = path
                break
    if readme is not None:
        ordered.append(readme)
        used.add(readme["path"])
        for path, title in readme_order(str(readme.get("content") or ""), folder):
            page = by_path.get(path)
            if page is None or page["path"] in used:
                continue
            page = {**page, "title": title}
            ordered.append(page)
            used.add(page["path"])
    for page in sorted(pages, key=lambda p: p["path"].lower()):
        if page["path"] not in used:
            ordered.append(page)
    return ordered


def _warnings_of(project: dict) -> list[str]:
    try:
        warnings = json.loads(project.get("knowledge_warnings") or "[]")
    except ValueError:
        warnings = []
    return [str(w) for w in warnings] if isinstance(warnings, list) else []


def cached_pages(db: Connection, project_id: int, content: bool = False) -> list[dict]:
    cols = "path, title, size, sha, fetched_at" + (", content" if content else "")
    return fetch_all(db, f"SELECT {cols} FROM project_knowledge_cache WHERE project_id = :id ORDER BY id",
                     {"id": project_id})


def cached_page(db: Connection, project_id: int, path: str) -> dict | None:
    return fetch_one(db, """SELECT path, title, size, sha, content, fetched_at FROM project_knowledge_cache
                            WHERE project_id = :id AND path = :path""", {"id": project_id, "path": path})


def knowledge_view(db: Connection, project: dict) -> dict[str, Any]:
    """The list the Knowledge page shows."""
    from .project_config import parse_config, ConfigError, default_config

    folder = KNOWLEDGE_DEFAULT
    raw = str(project.get("config_json") or "")
    if raw:
        try:
            knowledge = parse_config_from_stored(raw).knowledge
            folder = "" if knowledge is False else folder_of(knowledge if knowledge not in (None, "") else KNOWLEDGE_DEFAULT)
        except (ConfigError, ValueError, TypeError):
            folder = KNOWLEDGE_DEFAULT
    else:
        folder = KNOWLEDGE_DEFAULT
    pages = cached_pages(db, int(project["id"]), content=True)
    ordered = order_pages(pages, folder)
    fetched = ""
    for page in pages:
        if str(page.get("fetched_at") or "") > fetched:
            fetched = str(page["fetched_at"])
    repo = str(project.get("github_repo") or "")
    branch = str(project.get("base_branch") or "main")
    return {
        "folder": folder,
        "commit": str(project.get("knowledge_commit") or ""),
        "fetched_at": fetched or str(project.get("config_checked_at") or ""),
        "github_repo": repo,
        "base_branch": branch,
        "warnings": _warnings_of(project),
        "pages": [{"path": p["path"], "title": p["title"], "size": int(p["size"]), "sha": p["sha"]} for p in ordered],
    }


def parse_config_from_stored(raw: str):
    """The stored normalised config (JSON) as a ProjectConfig."""
    from .project_config import ProjectConfig

    data = json.loads(raw)
    return ProjectConfig.model_validate(data)


def fetch_knowledge(client: Any, installation_id: int, owner: str, repo: str, ref: str,
                    config: Any) -> tuple[list[dict], list[str], str, bool]:
    """([{path, title, sha, size, content}], warnings, commit sha, certain). Not certain: keep the cached copy."""
    from .github_app import GitHubAppError

    raw = getattr(config, "knowledge", None)
    if raw is False:
        return [], [], "", True
    single = raw if isinstance(raw, str) and raw.lower().endswith(".md") else ""
    folder = folder_of(raw if raw not in (None, "") else KNOWLEDGE_DEFAULT)
    warnings: list[str] = []
    try:
        listing = client.tree(installation_id, owner, repo, ref, recursive=True)
    except GitHubAppError as e:
        return [], [f"Could not list the knowledge pages: {e}"], "", False
    if listing.get("truncated"):
        warnings.append("The repository tree is too large to list completely; some knowledge pages may be missing.")
    commit = ""
    try:
        commit = client.commit_sha(installation_id, owner, repo, ref)
    except (GitHubAppError, AttributeError):
        commit = str(listing.get("sha") or "")

    candidates: list[dict] = []
    for entry in listing.get("entries") or []:
        path = str(entry.get("path") or "")
        if entry.get("type") != "blob":
            continue
        if str(entry.get("mode") or "") == "120000":
            if (single and path == single) or (folder and path.startswith(folder)):
                warnings.append(f"{path} is skipped: it is a link, not a file in the repository.")
            continue
        if single:
            if path != single:
                continue
        else:
            if not folder or not path.startswith(folder):
                continue
            if not path.lower().endswith(".md"):
                continue
            if not inside_folder(path, folder):
                warnings.append(f"{path} is skipped: it is outside the knowledge folder.")
                continue
        candidates.append(entry)
    candidates.sort(key=lambda e: str(e.get("path") or "").lower())

    pages: list[dict] = []
    for entry in candidates:
        path = str(entry["path"])
        size = int(entry.get("size") or 0)
        if size > KNOWLEDGE_MAX_BYTES:
            warnings.append(f"{path} is skipped: it is larger than {KNOWLEDGE_MAX_BYTES // 1024} KB.")
            continue
        if len(pages) >= KNOWLEDGE_MAX_FILES:
            warnings.append(f"Only the first {KNOWLEDGE_MAX_FILES} knowledge pages are shown; {path} and later ones are skipped.")
            break
        try:
            found = client.file_contents(installation_id, owner, repo, path, ref)
        except GitHubAppError as e:
            warnings.append(f"{path} was skipped: {e}")
            continue
        if found is None:
            warnings.append(f"{path} was not found on {ref}.")
            continue
        content = str(found.get("content") or "")
        nbytes = len(content.encode("utf-8"))
        if max(nbytes, int(found.get("size") or 0), size) > KNOWLEDGE_MAX_BYTES:
            warnings.append(f"{path} is skipped: it is larger than {KNOWLEDGE_MAX_BYTES // 1024} KB.")
            continue
        pages.append({"path": path, "title": page_title(content, path), "sha": found["sha"],
                      "size": int(found.get("size") or nbytes), "content": content})

    ordered = pages if single else order_pages(pages, folder)
    return ordered, warnings, commit, True


def store_knowledge(db: Connection, project_id: int, pages: list[dict], warnings: list[str], commit: str) -> None:
    now = now_iso()
    db.execute("DELETE FROM project_knowledge_cache WHERE project_id = :id", {"id": project_id})
    for page in pages:
        db.execute(
            """INSERT INTO project_knowledge_cache (project_id, path, title, sha, size, content, fetched_at)
             VALUES (:p, :path, :title, :sha, :size, :content, :now)""",
            {"p": project_id, "path": page["path"], "title": page["title"], "sha": page["sha"],
             "size": page["size"], "content": page["content"], "now": now},
        )
    db.execute("UPDATE projects SET knowledge_commit = :c, knowledge_warnings = :w WHERE id = :id",
               {"c": commit, "w": json.dumps(warnings), "id": project_id})


def clear_knowledge(db: Connection, project_id: int) -> None:
    db.execute("DELETE FROM project_knowledge_cache WHERE project_id = :id", {"id": project_id})
    db.execute("UPDATE projects SET knowledge_commit = '', knowledge_warnings = '' WHERE id = :id", {"id": project_id})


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
        wanted = force or to_int(fresh.get("knowledge_wanted") or 0) == 1
        if not wanted:
            mark_check_pending(db, pid, False)
            return {"added": False, "key": "", "pending": False, "skipped": "not wanted",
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
    set_knowledge_wanted(db, int(project["id"]), True)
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
    """What the Knowledge tab and the GitHub panel show about AGENTS.md and docs/knowledge/."""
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

