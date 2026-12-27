"""The server's GitHub App: it reads GitHub, and it mints short-lived tokens for jobs.

The server itself only READS GitHub through this client: repository metadata, file contents, pull requests,
reviews, comments, check runs and commit statuses. It never opens, reviews, comments on or merges anything.
Jobs get a separate installation token, limited to that job's repository and gone within the hour; the
person's own token is the fallback when the installation may only read.

Config (environment or .env):
- GITHUB_APP_ID: the App's numeric id.
- GITHUB_APP_SLUG: the App's URL name (github.com/apps/<slug>), for the install link.
- GITHUB_APP_PRIVATE_KEY: the PEM text (literal "\\n" is accepted for newlines), or
  GITHUB_APP_PRIVATE_KEY_PATH: a file holding it.
- GITHUB_WEBHOOK_SECRET: the webhook secret (checked by the webhook route, not here).
- GITHUB_API_URL: default https://api.github.com.

Auth: an RS256 JWT signed with the App key authenticates as the App. Installation access tokens (one per
installation, valid one hour) are cached until shortly before they expire. Tokens and the key are never
logged and never put in an error message.
"""

from __future__ import annotations

import base64
import os
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable

import httpx

DEFAULT_API_URL = "https://api.github.com"
# An installation token is renewed when it has less than this left (GitHub gives one hour).
TOKEN_MARGIN_SECONDS = 300
# The App JWT: GitHub allows at most 10 minutes. iat is backdated for clock drift.
JWT_LIFETIME_SECONDS = 540
JWT_BACKDATE_SECONDS = 60
MAX_PAGES = 30
PER_PAGE = 100
USER_AGENT = "ticket-runner-github-app"

# Permissions of a job's installation token: that one repository, contents and pull requests writable.
JOB_TOKEN_PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "checks": "read",
    "statuses": "read",
    "metadata": "read",
}

# Tests replace this with an httpx.MockTransport. None uses the real network.
TRANSPORT: httpx.BaseTransport | None = None

# (api_url, app_id, installation_id) -> (token, expires_at epoch seconds). Shared by every client in the
# process, so a request-scoped client still reuses the token.
_TOKEN_CACHE: dict[tuple[str, str, int], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()


class GitHubAppError(RuntimeError):
    """A GitHub App call failed. The message is safe to show: no token, no key."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def app_settings() -> dict[str, str] | None:
    """The App settings, or None when the App is not configured (no id or no key)."""
    app_id = _env("GITHUB_APP_ID")
    key = os.environ.get("GITHUB_APP_PRIVATE_KEY", "")
    if key.strip() == "":
        path = _env("GITHUB_APP_PRIVATE_KEY_PATH")
        if path != "":
            try:
                with open(path, encoding="utf-8") as fh:
                    key = fh.read()
            except OSError:
                key = ""
    key = key.replace("\\n", "\n").strip()
    if app_id == "" or key == "":
        return None
    return {
        "app_id": app_id,
        "slug": _env("GITHUB_APP_SLUG"),
        "private_key": key,
        "api_url": (_env("GITHUB_API_URL") or DEFAULT_API_URL).rstrip("/"),
    }


def app_configured() -> bool:
    return app_settings() is not None


def install_url(slug: str | None = None) -> str:
    """Where an owner installs the App on a repository. '' when the slug is not set."""
    slug = _env("GITHUB_APP_SLUG") if slug is None else slug
    return "" if slug == "" else "https://github.com/apps/" + slug + "/installations/new"


def app_bot_login(slug: str | None = None) -> str:
    """The App's bot account on GitHub (`<slug>[bot]`), or '' when the slug is not set."""
    slug = _env("GITHUB_APP_SLUG") if slug is None else slug
    return "" if slug == "" else slug + "[bot]"


def permissions_may_write(permissions: Any) -> bool:
    """True when the installation (or a token) grants contents write and pull requests write."""
    if not isinstance(permissions, dict):
        return False
    return str(permissions.get("contents") or "") == "write" and str(permissions.get("pull_requests") or "") == "write"


def clear_token_cache() -> None:
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _parse_time(value: Any) -> float:
    if not isinstance(value, str) or value == "":
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _next_link(header: str) -> str | None:
    for part in header.split(","):
        m = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', part)
        if m:
            return m.group(1)
    return None


class GitHubApp:
    """A client for one GitHub App. Read helpers return plain dicts or lists of dicts. Job tokens are minted
    separately and never cached with the read-only installation token."""

    def __init__(self, app_id: str, private_key: str, api_url: str = DEFAULT_API_URL, slug: str = "",
                 transport: httpx.BaseTransport | None = None, clock: Callable[[], float] = time.time,
                 timeout: float = 20.0) -> None:
        self.app_id = str(app_id)
        self._private_key = private_key
        self.api_url = api_url.rstrip("/")
        self.slug = slug
        self.clock = clock
        self._http = httpx.Client(transport=transport, timeout=timeout, follow_redirects=True,
                                  headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT,
                                           "X-GitHub-Api-Version": "2022-11-28"})

    def __repr__(self) -> str:  # never show the key
        return f"GitHubApp(app_id={self.app_id!r}, api_url={self.api_url!r})"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubApp":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- auth ---------------------------------------------------------------------------------------

    def app_jwt(self) -> str:
        """The RS256 JWT that authenticates as the App (iss = app id, at most 10 minutes)."""
        import jwt

        now = int(self.clock())
        claims = {"iat": now - JWT_BACKDATE_SECONDS, "exp": now + JWT_LIFETIME_SECONDS, "iss": self.app_id}
        try:
            return jwt.encode(claims, self._private_key, algorithm="RS256")
        except Exception:  # noqa: BLE001 - a bad key must not leak into the message
            raise GitHubAppError("The GitHub App private key could not be used. Check GITHUB_APP_PRIVATE_KEY.") from None

    def installation_token(self, installation_id: int) -> str:
        """An installation access token, from the cache while it has more than TOKEN_MARGIN_SECONDS left."""
        key = (self.api_url, self.app_id, int(installation_id))
        with _TOKEN_LOCK:
            cached = _TOKEN_CACHE.get(key)
        if cached is not None and cached[1] - self.clock() > TOKEN_MARGIN_SECONDS:
            return cached[0]
        data = self._call("POST", f"/app/installations/{int(installation_id)}/access_tokens", auth="app")
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or token == "":
            raise GitHubAppError("GitHub did not return an installation token.")
        expires = _parse_time(data.get("expires_at")) or (self.clock() + 3600)
        with _TOKEN_LOCK:
            _TOKEN_CACHE[key] = (token, expires)
        return token

    def job_installation_token(self, installation_id: int, repository: str) -> dict[str, Any]:
        """An installation token for one repository, with JOB_TOKEN_PERMISSIONS. Not cached: each job (and each
        renewal) gets its own. Returns {token, expires_at, permissions}. Raises GitHubAppError."""
        data = self._call("POST", f"/app/installations/{int(installation_id)}/access_tokens", auth="app",
                          json_body={"repositories": [str(repository)], "permissions": dict(JOB_TOKEN_PERMISSIONS)})
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or token == "":
            raise GitHubAppError("GitHub did not return an installation token.")
        expires = data.get("expires_at") if isinstance(data, dict) else None
        permissions = data.get("permissions") if isinstance(data, dict) and isinstance(data.get("permissions"), dict) else {}
        return {"token": token, "expires_at": str(expires or ""), "permissions": permissions}

    # --- transport ----------------------------------------------------------------------------------

    def _headers(self, auth: str | int) -> dict[str, str]:
        if auth == "app":
            return {"Authorization": "Bearer " + self.app_jwt()}
        return {"Authorization": "token " + self.installation_token(int(auth))}

    def _send(self, method: str, url: str, auth: str | int, params: dict | None = None,
              json_body: dict | None = None) -> httpx.Response:
        if not url.startswith("http"):
            url = self.api_url + url
        try:
            return self._http.request(method, url, params=params, json=json_body, headers=self._headers(auth))
        except httpx.HTTPError as e:
            raise GitHubAppError("Could not reach GitHub: " + type(e).__name__ + ".") from None

    @staticmethod
    def _what(method: str, url: str) -> str:
        path = re.sub(r"^https?://[^/]+", "", url).split("?")[0]
        return method + " " + path

    def _check(self, response: httpx.Response, method: str, url: str) -> Any:
        if response.status_code >= 400:
            message = ""
            try:
                body = response.json()
                if isinstance(body, dict) and isinstance(body.get("message"), str):
                    message = body["message"]
            except ValueError:
                message = ""
            text = "GitHub answered " + str(response.status_code) + " to " + self._what(method, url)
            raise GitHubAppError(text + (": " + message[:300] if message else "") + ".", response.status_code)
        if response.status_code == 204 or response.content == b"":
            return {}
        try:
            return response.json()
        except ValueError:
            raise GitHubAppError("GitHub sent something that is not JSON for " + self._what(method, url) + ".") from None

    def _call(self, method: str, path: str, auth: str | int, params: dict | None = None,
              json_body: dict | None = None) -> Any:
        response = self._send(method, path, auth, params, json_body)
        return self._check(response, method, path)

    def _get_or_none(self, path: str, auth: str | int, params: dict | None = None) -> Any:
        """GET that returns None on 404."""
        response = self._send("GET", path, auth, params)
        if response.status_code == 404:
            return None
        return self._check(response, "GET", path)

    def _paginate(self, path: str, auth: str | int, params: dict | None = None, items_key: str | None = None) -> list[dict]:
        """Every page of a list endpoint (Link: rel="next"). items_key reads lists wrapped in an object."""
        out: list[dict] = []
        url: str | None = path
        query: dict | None = {"per_page": PER_PAGE, **(params or {})}
        for _ in range(MAX_PAGES):
            if url is None:
                break
            response = self._send("GET", url, auth, query)
            data = self._check(response, "GET", url)
            items = data.get(items_key) if items_key and isinstance(data, dict) else data
            if isinstance(items, list):
                out += [i for i in items if isinstance(i, dict)]
            url = _next_link(response.headers.get("link", ""))
            query = None  # the next link carries its own query
        return out

    # --- read helpers -------------------------------------------------------------------------------

    def find_installation(self, owner: str, repo: str) -> dict | None:
        """{id, account, repository_selection, permissions} of the installation on owner/repo, or None when the
        App is not installed there."""
        data = self._get_or_none(f"/repos/{owner}/{repo}/installation", "app")
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            return None
        account = data.get("account") if isinstance(data.get("account"), dict) else {}
        permissions = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
        return {"id": int(data["id"]), "account": str(account.get("login") or ""),
                "repository_selection": str(data.get("repository_selection") or ""),
                "permissions": {str(k): str(v) for k, v in permissions.items()}}

    def repo_info(self, installation_id: int, owner: str, repo: str) -> dict:
        data = self._call("GET", f"/repos/{owner}/{repo}", installation_id)
        return {"full_name": str(data.get("full_name") or owner + "/" + repo),
                "default_branch": str(data.get("default_branch") or ""),
                "private": bool(data.get("private")), "archived": bool(data.get("archived"))}

    def file_contents(self, installation_id: int, owner: str, repo: str, path: str, ref: str) -> dict | None:
        """{path, sha, size, content} of a file at ref (content decoded as UTF-8), or None when it is not there."""
        data = self._get_or_none(f"/repos/{owner}/{repo}/contents/{path.lstrip('/')}", installation_id, {"ref": ref})
        if data is None:
            return None
        if isinstance(data, list) or not isinstance(data, dict) or data.get("type") not in (None, "file"):
            raise GitHubAppError(path + " is a folder, not a file.")
        raw = data.get("content")
        if data.get("encoding") == "base64" and isinstance(raw, str):
            try:
                content = base64.b64decode(raw).decode("utf-8", "replace")
            except ValueError:
                raise GitHubAppError("GitHub sent " + path + " in a form that could not be decoded.") from None
        elif isinstance(raw, str) and raw != "":
            content = raw
        else:
            # Files over 1 MB come without content.
            raise GitHubAppError(path + " is too large to read through the contents API.")
        return {"path": str(data.get("path") or path), "sha": str(data.get("sha") or ""),
                "size": int(data.get("size") or 0), "content": content}

    def list_directory(self, installation_id: int, owner: str, repo: str, path: str, ref: str) -> list[dict] | None:
        """[{path, type, sha, size}] of one folder at ref, or None when it is not there."""
        data = self._get_or_none(f"/repos/{owner}/{repo}/contents/{path.strip('/')}", installation_id, {"ref": ref})
        if data is None:
            return None
        if not isinstance(data, list):
            raise GitHubAppError(path + " is a file, not a folder.")
        return [{"path": str(i.get("path") or ""), "type": str(i.get("type") or ""), "sha": str(i.get("sha") or ""),
                 "size": int(i.get("size") or 0)} for i in data if isinstance(i, dict)]

    def tree(self, installation_id: int, owner: str, repo: str, ref: str, recursive: bool = True) -> dict:
        """{sha, truncated, entries: [{path, type: blob|tree, sha, size}]} of the git tree at ref."""
        params = {"recursive": "1"} if recursive else None
        data = self._call("GET", f"/repos/{owner}/{repo}/git/trees/{ref}", installation_id, params)
        entries = [{"path": str(e.get("path") or ""), "type": str(e.get("type") or ""), "sha": str(e.get("sha") or ""),
                    "size": int(e.get("size") or 0), "mode": str(e.get("mode") or "")}
                   for e in (data.get("tree") or []) if isinstance(e, dict)]
        return {"sha": str(data.get("sha") or ""), "truncated": bool(data.get("truncated")), "entries": entries}

    def commit_sha(self, installation_id: int, owner: str, repo: str, ref: str) -> str:
        """The commit sha of a branch or other ref, or '' when GitHub does not have it."""
        data = self._get_or_none(f"/repos/{owner}/{repo}/commits/{ref}", installation_id)
        if not isinstance(data, dict):
            return ""
        return str(data.get("sha") or "")

    def user_permission(self, installation_id: int, owner: str, repo: str, login: str) -> str:
        """The GitHub user's access to the repository: admin, write, read or none. Only needs the Metadata (read)
        permission every App has. "none" when GitHub does not know the user (404)."""
        from urllib.parse import quote

        data = self._get_or_none(f"/repos/{owner}/{repo}/collaborators/{quote(login, safe='')}/permission",
                                 installation_id)
        if not isinstance(data, dict):
            return "none"
        return str(data.get("permission") or "none")

    def pull_request(self, installation_id: int, owner: str, repo: str, number: int) -> dict | None:
        """The pull request (GitHub's object), or None when there is no such pull request."""
        return self._get_or_none(f"/repos/{owner}/{repo}/pulls/{int(number)}", installation_id)

    def pull_request_review_decision(self, installation_id: int, owner: str, repo: str, number: int) -> dict:
        """{review_decision, requested_reviewers} from GraphQL. Empty strings/lists when GitHub has none.

        reviewDecision is REVIEW_REQUIRED, APPROVED, CHANGES_REQUESTED, or '' when the repository has no
        required reviews. requested_reviewers are logins and team slugs GitHub is waiting on."""
        query = """
        query($owner: String!, $name: String!, $number: Int!) {
          repository(owner: $owner, name: $name) {
            pullRequest(number: $number) {
              reviewDecision
              reviewRequests(first: 50) {
                nodes {
                  requestedReviewer {
                    __typename
                    ... on User { login }
                    ... on Bot { login }
                    ... on Mannequin { login }
                    ... on Team { slug name }
                  }
                }
              }
            }
          }
        }
        """
        data = self._call("POST", "/graphql", installation_id, json_body={
            "query": query, "variables": {"owner": owner, "name": repo, "number": int(number)},
        })
        if not isinstance(data, dict):
            return {"review_decision": "", "requested_reviewers": []}
        repo_data = ((data.get("data") or {}) if isinstance(data.get("data"), dict) else {}).get("repository")
        pr = repo_data.get("pullRequest") if isinstance(repo_data, dict) else None
        if not isinstance(pr, dict):
            return {"review_decision": "", "requested_reviewers": []}
        names: list[str] = []
        requests = pr.get("reviewRequests") if isinstance(pr.get("reviewRequests"), dict) else {}
        for node in requests.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            who = node.get("requestedReviewer") if isinstance(node.get("requestedReviewer"), dict) else {}
            name = str(who.get("login") or who.get("slug") or who.get("name") or "")
            if name and name not in names:
                names.append(name)
        decision = pr.get("reviewDecision")
        return {"review_decision": "" if decision is None else str(decision), "requested_reviewers": names}

    def pull_request_files(self, installation_id: int, owner: str, repo: str, number: int) -> list[dict]:
        return self._paginate(f"/repos/{owner}/{repo}/pulls/{int(number)}/files", installation_id)

    def pull_request_reviews(self, installation_id: int, owner: str, repo: str, number: int) -> list[dict]:
        return self._paginate(f"/repos/{owner}/{repo}/pulls/{int(number)}/reviews", installation_id)

    def pull_request_review_comments(self, installation_id: int, owner: str, repo: str, number: int) -> list[dict]:
        return self._paginate(f"/repos/{owner}/{repo}/pulls/{int(number)}/comments", installation_id)

    def issue_comments(self, installation_id: int, owner: str, repo: str, number: int) -> list[dict]:
        return self._paginate(f"/repos/{owner}/{repo}/issues/{int(number)}/comments", installation_id)

    def check_runs(self, installation_id: int, owner: str, repo: str, sha: str) -> list[dict]:
        return self._paginate(f"/repos/{owner}/{repo}/commits/{sha}/check-runs", installation_id, items_key="check_runs")

    def combined_status(self, installation_id: int, owner: str, repo: str, sha: str) -> dict:
        """{state, statuses: [...]} for a sha (the legacy commit statuses)."""
        data = self._call("GET", f"/repos/{owner}/{repo}/commits/{sha}/status", installation_id)
        statuses = [s for s in (data.get("statuses") or []) if isinstance(s, dict)]
        return {"state": str(data.get("state") or ""), "sha": str(data.get("sha") or sha), "statuses": statuses}


def app_client(transport: httpx.BaseTransport | None = None) -> GitHubApp | None:
    """The App client from the environment, or None when the App is not configured."""
    settings = app_settings()
    if settings is None:
        return None
    return GitHubApp(settings["app_id"], settings["private_key"], settings["api_url"], settings["slug"],
                     transport=transport if transport is not None else TRANSPORT)


REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")


def clean_github_repo(value: str) -> str:
    """'owner/name' from what a person typed (also accepts a github.com URL, a trailing .git, and extra path).
    '' stays ''. Raises ValueError for anything else."""
    value = value.strip()
    if value == "":
        return ""
    value = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", value, flags=re.I)
    value = re.sub(r"^git@github\.com:", "", value, flags=re.I)
    value = value.split("?", 1)[0].split("#", 1)[0]
    value = value.rstrip("/")
    parts = [p for p in value.split("/") if p != ""]
    if len(parts) >= 2:
        name = parts[1]
        if name.lower().endswith(".git"):
            name = name[:-4]
        value = parts[0] + "/" + name
    elif value.lower().endswith(".git"):
        value = value[:-4]
    if REPO_RE.fullmatch(value) is None or value.split("/")[1] in (".", ".."):
        raise ValueError("The GitHub repository must be owner/name, for example acme/shop. "
                         "You can also paste the GitHub address.")
    return value


def split_repo(github_repo: str) -> tuple[str, str]:
    owner, _, name = github_repo.partition("/")
    return owner, name
