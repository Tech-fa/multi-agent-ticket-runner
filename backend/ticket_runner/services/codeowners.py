"""GitHub CODEOWNERS: read the file, list protected patterns, and match a pull request's paths.

GitHub looks for the file at `.github/CODEOWNERS`, then `CODEOWNERS`, then `docs/CODEOWNERS`. The last
matching pattern wins. Patterns follow most gitignore rules; `!` and `[ ]` are not supported.
"""

from __future__ import annotations

import re
from typing import Any

CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
MATCHED_PATHS_MAX = 5


def parse_codeowners(text: str) -> list[tuple[str, list[str]]]:
    """[(pattern, [owners])] in file order. Comments and blank lines are skipped."""
    rules: list[tuple[str, list[str]]] = []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line == "":
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pattern, owners = parts[0], [p for p in parts[1:] if p]
        if pattern and owners:
            rules.append((pattern, owners))
    return rules


def protected_patterns(text: str) -> list[str]:
    """The path patterns CODEOWNERS names, unique, in file order."""
    seen: list[str] = []
    for pattern, _owners in parse_codeowners(text):
        if pattern not in seen:
            seen.append(pattern)
    return seen


def owners_for_path(text: str, path: str) -> list[str]:
    """Owners of the last matching rule, or [] when no rule matches."""
    matched: list[str] = []
    for pattern, owners in parse_codeowners(text):
        if path_matches(pattern, path):
            matched = owners
    return matched


def matching_paths(text: str, paths: list[str], limit: int = MATCHED_PATHS_MAX) -> list[str]:
    """Changed paths that a CODEOWNERS rule covers, unique, at most `limit`."""
    if not text or not paths:
        return []
    out: list[str] = []
    for path in paths:
        name = str(path or "").lstrip("/")
        if name == "" or name in out:
            continue
        if owners_for_path(text, name):
            out.append(name)
            if len(out) >= limit:
                break
    return out


def owners_for_paths(text: str, paths: list[str]) -> list[str]:
    """Every owner of a matching path, unique, without the leading @."""
    seen: list[str] = []
    for path in paths:
        for owner in owners_for_path(text, str(path or "").lstrip("/")):
            name = owner[1:] if owner.startswith("@") else owner
            if name and name not in seen:
                seen.append(name)
    return seen


def path_matches(pattern: str, path: str) -> bool:
    """True when a CODEOWNERS pattern covers this repository path."""
    path = path.lstrip("/")
    pattern = pattern.strip()
    if pattern == "" or path == "":
        return False
    anchored = pattern.startswith("/")
    directory = pattern.endswith("/")
    raw = pattern[1:] if anchored else pattern
    if directory:
        raw = raw[:-1]
    if raw == "":
        return False
    if not anchored and "/" not in raw:
        # A pattern with no slash matches in any directory, like gitignore.
        regex = _glob_regex(raw)
        for i, part in enumerate(path.split("/")):
            rest = "/".join(path.split("/")[i:])
            if re.fullmatch(regex, part) or (directory and re.fullmatch(regex, part)):
                return True
            if re.fullmatch(regex + "(?:/.*)?", rest):
                return True
        return False
    regex = _glob_regex(raw)
    if directory or not raw.endswith("/**"):
        regex = regex + "(?:/.*)?"
    return re.fullmatch(regex, path) is not None


def _glob_regex(pattern: str) -> str:
    i = 0
    out: list[str] = []
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        ch = pattern[i]
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def fetch_codeowners(client: Any, installation_id: int, owner: str, repo: str, ref: str) -> str:
    """The CODEOWNERS text at ref, or '' when the repository has none."""
    from .github_app import GitHubAppError

    for path in CODEOWNERS_PATHS:
        try:
            found = client.file_contents(installation_id, owner, repo, path, ref)
        except GitHubAppError:
            continue
        if found and isinstance(found.get("content"), str):
            return str(found["content"])
    return ""
