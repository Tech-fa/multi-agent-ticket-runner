"""Project knowledge pages: Markdown files under ticket-runner.yml `knowledge:` (default docs/knowledge/).

The server reads them at the head of the base branch with the config and the skills, keeps a copy in
project_knowledge_cache, and shows them on the board. Only .md files inside the folder are kept. Limits:
50 files, 200 KB each. README.md sets the order and titles of the list when it is there.
"""

from __future__ import annotations

import json
import posixpath
import re
from typing import Any
from urllib.parse import unquote

from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one

KNOWLEDGE_DEFAULT = "docs/knowledge/"
KNOWLEDGE_MAX_FILES = 50
KNOWLEDGE_MAX_BYTES = 200 * 1024
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_HEADING = re.compile(r"^#\s+(.+)$", re.M)


def folder_of(path: str) -> str:
    """The knowledge folder with a trailing slash."""
    folder = (path or KNOWLEDGE_DEFAULT).strip() or KNOWLEDGE_DEFAULT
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
            folder = folder_of(parse_config_from_stored(raw).knowledge)
        except (ConfigError, ValueError, TypeError):
            folder = KNOWLEDGE_DEFAULT
    else:
        folder = folder_of(default_config().knowledge)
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

    folder = folder_of(config.knowledge)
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
            if path.startswith(folder):
                warnings.append(f"{path} is skipped: it is a link, not a file in the repository.")
            continue
        if not path.startswith(folder):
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

    ordered = order_pages(pages, folder)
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
