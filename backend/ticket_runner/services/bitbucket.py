"""Bitbucket Cloud pull requests over the REST API 2.0. Port of src/bitbucket.php.

Credentials come from the checkout's origin URL:
  https://x-token-auth:TOKEN@bitbucket.org/ws/repo.git   (repository, project or workspace access token: Bearer)
  https://USER:APP_PASSWORD_OR_API_TOKEN@bitbucket.org/ws/repo.git   (Basic)
Requests go through a callable so tests can replace HTTP. Tokens never appear in errors.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Callable
from urllib.parse import quote, unquote, urlsplit

from .github import dig, php_str, php_trim

BB_API = "https://api.bitbucket.org/2.0"

# fn(method, url, auth, payload) -> (status, data)
HttpFn = Callable[[str, str, str, "dict | None"], "tuple[int, Any] | list"]
# fn(method, path or absolute URL, payload=None) -> (status, data)
ClientFn = Callable[..., "tuple[int, Any] | list"]

_REMOTE_PATTERNS = [
    re.compile(r"\Ahttps://(?:[^@/\s]*@)?bitbucket\.org/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z", re.ASCII),
    re.compile(r"\Agit@bitbucket\.org:([^/\s]+)/([^/\s]+?)(?:\.git)?\Z", re.ASCII),
    re.compile(r"\Assh://(?:git@)?bitbucket\.org/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z", re.ASCII),
]


def rawurlencode(value: str) -> str:
    return quote(value, safe="")


def url_credentials(remote: str) -> tuple[str, str] | None:
    """PHP parse_url() user and pass, rawurldecoded, for an https URL. None for any other scheme."""
    try:
        parts = urlsplit(php_trim(remote))
    except ValueError:
        return None
    if parts.scheme != "https" or not php_trim(remote).startswith("https:"):
        return None
    user = unquote(parts.username) if parts.username is not None else ""
    password = unquote(parts.password) if parts.password is not None else ""
    return user, password


def bb_parse_remote(remote: str) -> list[str] | None:
    """Split a git remote URL into [workspace, repo], or None when it is not Bitbucket."""
    remote = php_trim(remote)
    for pattern in _REMOTE_PATTERNS:
        m = pattern.search(remote)
        if m:
            return [m.group(1), m.group(2)]
    return None


def bb_parse_pr_url(url: str) -> list | None:
    """Split a Bitbucket pull request URL into [workspace, repo, id], or None."""
    m = re.search(
        r"\Ahttps://bitbucket\.org/([^/\s]+)/([^/\s]+)/pull-requests/(\d+)(?:/[^\s]*)?\Z", php_trim(url), re.ASCII
    )
    if not m:
        return None
    return [m.group(1), m.group(2), int(m.group(3))]


def bb_auth_from_remote(remote: str) -> str | None:
    """The Authorization header value for the credentials in a remote URL, or None when it carries none."""
    creds = url_credentials(remote)
    if creds is None:
        return None
    user, password = creds
    if password == "":
        return None
    if user == "" or user == "x-token-auth":
        return "Bearer " + password
    return "Basic " + base64.b64encode((user + ":" + password).encode("utf-8")).decode("ascii")


def bb_normalize_state(state: str) -> str:
    """Bitbucket states are OPEN, MERGED, DECLINED, SUPERSEDED. The app knows OPEN, MERGED, CLOSED."""
    state = state.upper()
    return "CLOSED" if state in ("DECLINED", "SUPERSEDED") else state


def bb_http(method: str, url: str, auth: str, payload: dict | None = None) -> tuple[int, Any]:
    """HTTP status and decoded JSON (None when empty or not JSON)."""
    import httpx

    headers = {"Authorization": auth, "Accept": "application/json"}
    content = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        content = json.dumps(payload)
    try:
        response = httpx.request(
            method, url, headers=headers, content=content, timeout=httpx.Timeout(30.0, connect=10.0)
        )
    except httpx.HTTPError as e:
        raise RuntimeError("Bitbucket request failed: " + str(e)) from None
    try:
        data = json.loads(response.text)
    except ValueError:
        data = None
    return response.status_code, data if isinstance(data, (dict, list)) else None


def bb_client(auth: str, http: HttpFn | None = None) -> ClientFn:
    """A client bound to one set of credentials: fn(method, path or absolute URL, payload=None) -> (status, data)."""
    send = http if http is not None else bb_http

    def client(method: str, path: str, payload: dict | None = None):
        url = path if path.startswith("https://") else BB_API + path
        if not url.startswith(BB_API + "/"):
            raise RuntimeError("Refusing to send Bitbucket credentials to another host.")
        return send(method, url, auth, payload)

    return client


def bb_error(status: int, data: Any, what: str) -> RuntimeError:
    message = dig(data, "error", "message")
    return RuntimeError(
        what + ": Bitbucket returned " + str(status) + (" (" + message + ")" if isinstance(message, str) else "") + "."
    )


def bb_repo_path(workspace: str, repo: str) -> str:
    return "/repositories/" + rawurlencode(workspace) + "/" + rawurlencode(repo)


def _values(data: Any) -> list:
    """foreach over `$data['values'] ?? []`."""
    values = dig(data, "values")
    if isinstance(values, dict):
        return list(values.values())
    return values if isinstance(values, list) else []


def bb_create_pr(client: ClientFn, workspace: str, repo: str, head: str, base: str, title: str, body: str) -> str:
    status, data = client("POST", bb_repo_path(workspace, repo) + "/pullrequests", {
        "title": title,
        "description": body,
        "source": {"branch": {"name": head}},
        "destination": {"branch": {"name": base}},
        "close_source_branch": False,
    })
    url = dig(data, "links", "html", "href")
    if status < 200 or status >= 300 or not isinstance(url, str):
        raise bb_error(status, data, "Could not open the pull request")
    return url


def _addcslashes(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def bb_list_prs(client: ClientFn, workspace: str, repo: str, head: str, base: str) -> list[str]:
    """URLs of open pull requests from head into base."""
    q = (
        'state="OPEN" AND source.branch.name="' + _addcslashes(head)
        + '" AND destination.branch.name="' + _addcslashes(base) + '"'
    )
    status, data = client("GET", bb_repo_path(workspace, repo) + "/pullrequests?q=" + rawurlencode(q))
    if status != 200 or data is None:
        raise bb_error(status, data, "Could not list pull requests")
    urls: list[str] = []
    for pr in _values(data):
        href = dig(pr, "links", "html", "href")
        if isinstance(href, str):
            urls.append(href)
    return urls


def bb_merge_pr(client: ClientFn, url: str) -> None:
    parts = bb_parse_pr_url(url)
    if parts is None:
        raise ValueError(url + " is not a Bitbucket pull request URL.")
    status, data = client("POST", bb_repo_path(parts[0], parts[1]) + "/pullrequests/" + str(parts[2]) + "/merge", {
        "close_source_branch": False,
        "merge_strategy": "merge_commit",
    })
    if status < 200 or status >= 300:
        raise bb_error(status, data, "Could not merge the pull request")


def bb_update_body(client: ClientFn, url: str, body: str) -> None:
    parts = bb_parse_pr_url(url)
    if parts is None:
        raise ValueError("--url must be a Bitbucket pull request URL.")
    status, data = client(
        "PUT", bb_repo_path(parts[0], parts[1]) + "/pullrequests/" + str(parts[2]), {"description": body}
    )
    if status < 200 or status >= 300:
        raise bb_error(status, data, "Could not update the pull request")


def bb_pr_lookup(client: ClientFn, url: str) -> dict[str, str] | None:
    """{'state', 'body'} or None."""
    parts = bb_parse_pr_url(url)
    if parts is None:
        return None
    try:
        status, data = client("GET", bb_repo_path(parts[0], parts[1]) + "/pullrequests/" + str(parts[2]))
    except RuntimeError:
        return None
    if status != 200 or not isinstance(dig(data, "state"), str):
        return None
    return {"state": bb_normalize_state(data["state"]), "body": php_str(dig(data, "description"))}


def _first_set(row: dict, *keys: str) -> Any:
    """`$row['a'] ?? $row['b'] ?? ...`"""
    for key in keys:
        if row.get(key) is not None:
            return row[key]
    return None


def bb_review_snapshot(client: ClientFn, url: str) -> dict[str, Any] | None:
    """The review snapshot the review loop expects: state, review_decision, comments.

    APPROVED when at least one participant approved and nobody requested changes.
    A participant who requested changes becomes a CHANGES_REQUESTED comment, so the ticket goes back.
    """
    from .review import merge_pr_comments, review_store_comment

    parts = bb_parse_pr_url(url)
    if parts is None:
        return None
    path = bb_repo_path(parts[0], parts[1]) + "/pullrequests/" + str(parts[2])
    try:
        status, pr = client("GET", path)
        if status != 200 or not isinstance(dig(pr, "state"), str):
            return None
        comments: list[dict] = []
        approved = False
        changes = False
        participants = dig(pr, "participants") or []
        if isinstance(participants, dict):
            participants = list(participants.values())
        for p in participants if isinstance(participants, list) else []:
            if not isinstance(p, dict):
                continue
            state = php_str(p.get("state")).lower()
            if p.get("approved", False) is True or state == "approved":
                approved = True
            if state == "changes_requested":
                changes = True
                user = p.get("user") if isinstance(p.get("user"), dict) else {}
                comments.append(review_store_comment({
                    "id": "changes:" + php_str(_first_set(user, "account_id", "uuid", "display_name"))
                    + ":" + php_str(p.get("participated_on")),
                    "author": php_str(user.get("display_name") if user.get("display_name") is not None else "Reviewer"),
                    "body": "",
                    "created_at": php_str(p.get("participated_on")),
                    "url": url,
                    "kind": "review",
                    "state": "CHANGES_REQUESTED",
                }))
        next_url: str | None = path + "/comments?pagelen=100"
        page = 0
        while next_url is not None and page < 20:
            cs, cd = client("GET", next_url)
            if cs != 200 or cd is None:
                return None
            for c in _values(cd):
                if not isinstance(c, dict) or c.get("deleted", False) is True or c.get("id") is None:
                    continue
                user = c.get("user") if isinstance(c.get("user"), dict) else {}
                is_bot = php_str(user.get("type")).lower() == "app_user"
                inline = isinstance(c.get("inline"), (dict, list))
                row = review_store_comment({
                    "id": ("inline:" if inline else "") + php_str(c["id"]),
                    "author": php_str(user.get("display_name")),
                    "body": php_str(dig(c, "content", "raw")),
                    "created_at": php_str(c.get("created_on")),
                    "url": php_str(dig(c, "links", "html", "href")),
                    "kind": "inline" if inline else "comment",
                    "state": "",
                })
                row.setdefault("bot", is_bot)
                comments.append(row)
            nxt = dig(cd, "next")
            next_url = nxt if isinstance(nxt, str) else None
            page += 1
    except RuntimeError:
        return None
    if approved and not changes:
        decision = "APPROVED"
    else:
        decision = "CHANGES_REQUESTED" if changes else ""
    return {
        "state": bb_normalize_state(php_str(pr["state"])),
        "review_decision": decision,
        "comments": merge_pr_comments([], comments),
    }
