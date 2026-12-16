"""Pull requests on whichever host a checkout lives on. Port of src/forge.php.

Each project (and its Cypress checkout) can be on GitHub or Bitbucket; the host and the credentials both
come from that checkout's origin URL. GitHub falls back to GH_TOKEN when the origin carries no token.
Bitbucket needs the token in the origin.
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, TypeVar

from .bitbucket import (
    ClientFn,
    HttpFn,
    bb_auth_from_remote,
    bb_client,
    bb_merge_pr,
    bb_parse_pr_url,
    bb_parse_remote,
    bb_pr_lookup,
    bb_review_snapshot,
    url_credentials,
)
from .github import (
    gh_bin,
    gh_git,
    gh_merge_pr,
    gh_parse_pr_url,
    gh_parse_remote,
    gh_pr_lookup,
    gh_token,
    gh_token_override,
    php_trim,
)

T = TypeVar("T")


def forge_kind(url: str) -> str:
    """'github', 'bitbucket', or '' for a remote URL or a pull request URL."""
    url = php_trim(url)
    if gh_parse_remote(url) is not None or gh_parse_pr_url(url) is not None:
        return "github"
    if bb_parse_remote(url) is not None or bb_parse_pr_url(url) is not None:
        return "bitbucket"
    return ""


def forge_label(kind: str) -> str:
    return "Bitbucket" if kind == "bitbucket" else ("GitHub" if kind == "github" else "the git host")


def forge_remote(directory: str) -> str | None:
    """The origin URL of a checkout, or None."""
    return None if directory == "" or not os.path.isdir(directory) else gh_git(directory, "remote get-url origin")


def forge_repo(url: str) -> list[str] | None:
    """[owner or workspace, repo] of a remote or pull request URL, or None."""
    parts = gh_parse_remote(url) or gh_parse_pr_url(url) or bb_parse_remote(url) or bb_parse_pr_url(url)
    return None if parts is None else [str(parts[0]).lower(), str(parts[1]).lower()]


def forge_github_token(remote: str) -> str:
    """A token in a GitHub https remote (https://TOKEN@github.com/..., https://x-access-token:TOKEN@github.com/...)."""
    creds = url_credentials(remote)
    if creds is None:
        return ""
    user, password = creds
    if password != "":
        return password
    return user if user != "" and user != "git" else ""


def forge_redact(text: str) -> str:
    """Remove credentials from any URL in a message."""
    return re.sub(r"(https?://)[^@/\s]+@", r"\1", text, flags=re.ASCII)


def forge_checkout_problem(directory: str) -> str:
    """Why pull requests cannot be opened or read from this checkout, or '' when they can."""
    remote = forge_remote(directory)
    if remote is None:
        return "has no origin remote"
    kind = forge_kind(remote)
    if kind == "":
        return "has an origin that is neither GitHub nor Bitbucket"
    if kind == "bitbucket" and bb_auth_from_remote(remote) is None:
        return "has a Bitbucket origin without a token (use https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git)"
    if kind == "github" and forge_github_token(remote) == "" and gh_token() == "":
        return "has a GitHub origin without a token, and GH_TOKEN is not set"
    return ""


def forge_with_github_token(remote: str, fn: Callable[[], T]) -> T:
    """Run fn with gh using the token from this checkout's origin, when it has one."""
    previous = gh_token_override.get()
    token = forge_github_token(remote)
    if token != "":
        gh_token_override.set(token)
    try:
        return fn()
    finally:
        gh_token_override.set(previous)


def forge_bitbucket_client(remote: str, http: HttpFn | None = None) -> ClientFn | None:
    """The Bitbucket client for a checkout, or None when its origin carries no token."""
    auth = bb_auth_from_remote(remote)
    return None if auth is None else bb_client(auth, http)


def forge_checkout_for_pr(pr_url: str, dirs: list[str]) -> str | None:
    """The checkout, among dirs, whose origin is the repository of pr_url. None when none is."""
    want = forge_repo(pr_url)
    if want is None:
        return None
    for directory in dirs:
        remote = forge_remote(str(directory))
        if remote is not None and forge_kind(remote) == forge_kind(pr_url) and forge_repo(remote) == want:
            return str(directory)
    return None


def forge_pr_lookup(url: str, dirs: list[str], http: HttpFn | None = None) -> dict[str, str] | None:
    """State and body of a pull request, read with the credentials of the checkout it belongs to."""
    directory = forge_checkout_for_pr(url, dirs)
    if directory is None:
        return None
    remote = forge_remote(directory) or ""
    if forge_kind(url) == "bitbucket":
        client = forge_bitbucket_client(remote, http)
        return None if client is None else bb_pr_lookup(client, url)
    return forge_with_github_token(remote, lambda: gh_pr_lookup(gh_bin(), directory, url))


def forge_review_snapshot(url: str, dirs: list[str], http: HttpFn | None = None) -> dict[str, Any] | None:
    """Review snapshot of a pull request (state, review_decision, comments), or None when it cannot be read."""
    directory = forge_checkout_for_pr(url, dirs)
    if directory is None:
        return None
    remote = forge_remote(directory) or ""
    if forge_kind(url) == "bitbucket":
        client = forge_bitbucket_client(remote, http)
        return None if client is None else bb_review_snapshot(client, url)
    from .review import gh_review_snapshot

    return forge_with_github_token(remote, lambda: gh_review_snapshot(gh_bin(), directory, url))


def forge_merge_pr(url: str, dirs: list[str], http: HttpFn | None = None) -> None:
    """Merge a pull request with the credentials of the checkout it belongs to.
    A pull request that is already merged is left as it is."""
    url = php_trim(url)
    directory = forge_checkout_for_pr(url, dirs)
    if directory is None:
        raise RuntimeError("Could not merge the pull request: no checkout matches " + url + ".")
    remote = forge_remote(directory) or ""
    known = forge_pr_lookup(url, [directory], http)
    state = str((known or {}).get("state") or "").upper()
    if state == "MERGED":
        return
    if state == "CLOSED":
        raise RuntimeError("Could not merge the pull request: " + url + " is closed.")
    if forge_kind(url) == "bitbucket":
        client = forge_bitbucket_client(remote, http)
        if client is None:
            raise RuntimeError("Could not merge the pull request: the Bitbucket origin has no token.")
        bb_merge_pr(client, url)
        return
    forge_with_github_token(remote, lambda: gh_merge_pr(gh_bin(), directory, url))


def forge_pr_url_problems(urls: list[str]) -> list[str]:
    problems: list[str] = []
    kept = 0
    for url in urls:
        url = php_trim(str(url))
        if url == "":
            continue
        kept += 1
        if gh_parse_pr_url(url) is None and bb_parse_pr_url(url) is None:
            problems.append(
                url + " is not a pull request URL (https://github.com/OWNER/REPO/pull/N or "
                "https://bitbucket.org/WORKSPACE/REPO/pull-requests/N)."
            )
    if kept == 0:
        problems.append("done requires a pull request URL.")
    return problems


def forge_pr_number(url: str) -> int | None:
    """Text after "PR" on the board: the number of a pull request URL on either host, or None."""
    parts = gh_parse_pr_url(url) or bb_parse_pr_url(url)
    return None if parts is None else int(parts[2])
