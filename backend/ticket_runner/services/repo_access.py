"""Whether a person can push to a project's GitHub repository, asked through the GitHub App.

Agents clone and push with their person's own GitHub login, so a member without write access gets jobs that fail.
The server checks it (GET /repos/{owner}/{repo}/collaborators/{login}/permission, which only needs the Metadata
read permission every App has) and:

- creating a project, or changing its repository, needs write access (the instance admin is not checked);
- join requests and member lists show each person's access, so the admin knows whom to add on GitHub;
- a job is not handed out in a project whose repository the person cannot push to.

Answers are kept for a while (a "yes" longer than a "no", so someone just added on GitHub is let in soon). When
GitHub cannot be asked, or the App is not configured, the answer is "unknown": creating fails closed, the rest
lets the person through.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from ..coerce import to_int, to_str
from .github_app import GitHubApp, GitHubAppError, app_client, split_repo

WRITE = "write"
READ = "read"
NONE = "none"
UNKNOWN = "unknown"

KEEP_YES_SECONDS = 600
KEEP_NO_SECONDS = 60

_cache: dict[tuple[int, str, str], tuple[str, float]] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _level(permission: str) -> str:
    """GitHub's admin/write (maintain shows as write) is enough to push; read and triage are not."""
    if permission in ("admin", "write", "maintain"):
        return WRITE
    if permission in ("read", "triage"):
        return READ
    return NONE


def access(installation_id: int, github_repo: str, login: str, client: GitHubApp | None = None,
           now: float | None = None) -> str:
    """write, read, none or unknown: what login can do in github_repo."""
    login = (login or "").strip()
    if installation_id <= 0 or github_repo == "" or login == "":
        return UNKNOWN
    key = (int(installation_id), github_repo.lower(), login.lower())
    now = time.monotonic() if now is None else now
    with _lock:
        cached = _cache.get(key)
    if cached is not None and cached[1] > now:
        return cached[0]
    own = client is None
    client = client if client is not None else app_client()
    if client is None:
        return UNKNOWN
    try:
        owner, name = split_repo(github_repo)
        level = _level(client.user_permission(int(installation_id), owner, name, login))
    except GitHubAppError:
        return UNKNOWN
    finally:
        if own:
            client.close()
    with _lock:
        _cache[key] = (level, now + (KEEP_YES_SECONDS if level == WRITE else KEEP_NO_SECONDS))
    return level


def project_access(project: dict | None, login: str, client: GitHubApp | None = None) -> str:
    """access() for a project's linked repository; "" when the project has no repository."""
    if not isinstance(project, dict) or to_str(project.get("github_repo") or "") == "":
        return ""
    return access(to_int(project.get("installation_id") or 0), to_str(project["github_repo"]), login, client)


def no_access_message(github_repo: str, login: str, level: str) -> str:
    what = "can only read" if level == READ else "has no access to"
    return (f"{login} {what} {github_repo} on GitHub, and agents push with your own GitHub login. "
            f"Ask the repository's owner to add {login} as a collaborator with write access.")


def require_write(installation_id: int, github_repo: str, login: str, client: GitHubApp | None = None) -> None:
    """Raises ValueError unless login can push to github_repo. Unknown (GitHub could not be asked) is refused."""
    level = access(installation_id, github_repo, login, client)
    if level == WRITE:
        return
    if level == UNKNOWN:
        raise ValueError(f"Could not ask GitHub whether {login} can push to {github_repo}. Try again in a minute.")
    raise ValueError(no_access_message(github_repo, login, level))


def access_out(level: str) -> dict[str, Any]:
    """For the API: {github_access: write|read|none|unknown|""}."""
    return {"github_access": level}
