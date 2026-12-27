"""A fake GitHub API for the App tests: an httpx.MockTransport answering recorded-shape JSON. Never the network."""

from __future__ import annotations

import base64
import json
from typing import Any, Callable

import httpx
import pytest

API = "https://api.github.test"
APP_ID = "12345"
SLUG = "ticket-runner-test"
INSTALLATION = 777
TOKEN = "ghs_installationtoken0000000000000000"
JOB_TOKEN = "ghs_jobtoken111111111111111111111111"
WRITE_PERMISSIONS = {"contents": "write", "pull_requests": "write", "checks": "read", "statuses": "read",
                     "metadata": "read"}
READ_PERMISSIONS = {"contents": "read", "pull_requests": "read", "checks": "read", "statuses": "read",
                    "metadata": "read"}


def rsa_pem() -> tuple[str, Any]:
    """A fresh test RSA key: (private PEM, public key)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return pem, key.public_key()


_KEY: tuple[str, Any] | None = None


def app_key() -> tuple[str, Any]:
    global _KEY
    if _KEY is None:
        _KEY = rsa_pem()
    return _KEY


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def contents(path: str, text: str, sha: str = "") -> dict:
    """The shape of GET /repos/{o}/{r}/contents/{path} for a file."""
    return {"type": "file", "encoding": "base64", "name": path.rsplit("/", 1)[-1], "path": path,
            "sha": sha or ("sha-" + path), "size": len(text.encode()), "content": b64(text),
            "url": f"{API}/repos/x/y/contents/{path}", "html_url": f"https://github.com/x/y/blob/main/{path}"}


class FakeGitHub:
    """routes: {"GET /path": body | (status, body) | (status, body, headers) | callable(request) -> httpx.Response}.
    A missing route is a 404 like GitHub's. requests keeps every request seen.

    A person's access to a repository (GET .../collaborators/{login}/permission) is permissions[login], else
    default_permission ("write": everyone can push unless a test says otherwise)."""

    def __init__(self, routes: dict[str, Any] | None = None, token_ttl: str = "2099-01-01T00:00:00Z") -> None:
        self.routes: dict[str, Any] = {
            f"POST /app/installations/{INSTALLATION}/access_tokens": (201, {"token": TOKEN, "expires_at": token_ttl}),
            **(routes or {}),
        }
        self.requests: list[httpx.Request] = []
        self.permissions: dict[str, str] = {}
        self.default_permission = "write"
        self.installation_permissions: dict[str, str] = dict(WRITE_PERMISSIONS)
        self.job_token_ttl = token_ttl

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = request.method + " " + request.url.path
        found = self.routes.get(key + ("?" + request.url.query.decode() if request.url.query else ""))
        if found is None:
            found = self.routes.get(key)
        if request.method == "POST" and request.url.path.endswith("/access_tokens") and not callable(found):
            scoped = self._access_token(request)
            if scoped is not None:
                return scoped
        if found is None and request.method == "GET" and request.url.path.endswith("/permission") \
                and "/collaborators/" in request.url.path:
            login = request.url.path.rsplit("/", 2)[-2]
            return httpx.Response(200, json={"permission": self.permissions.get(login, self.default_permission),
                                             "role_name": "write", "user": {"login": login}})
        if found is None:
            return httpx.Response(404, json={"message": "Not Found", "documentation_url": "https://docs.github.com/rest"})
        if callable(found):
            return found(request)
        status, body, headers = 200, found, {}
        if isinstance(found, tuple):
            status, body = found[0], found[1]
            headers = found[2] if len(found) > 2 else {}
        if request.method == "GET" and request.url.path.endswith("/installation") and isinstance(body, dict) \
                and "permissions" not in body:
            body = {**body, "permissions": dict(self.installation_permissions)}
        return httpx.Response(status, json=body, headers=headers)

    def _access_token(self, request: httpx.Request) -> httpx.Response | None:
        """A scoped job token when the body names repositories. None: use the default unscoped route."""
        try:
            payload = json.loads(request.content.decode() or "{}") if request.content else {}
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        repos = payload.get("repositories") if isinstance(payload.get("repositories"), list) else None
        if not repos:
            return None
        wanted = payload.get("permissions") if isinstance(payload.get("permissions"), dict) else None
        if wanted and wanted.get("contents") == "write" and self.installation_permissions.get("contents") != "write":
            return httpx.Response(422, json={"message": "The permissions requested are not granted to this installation."})
        granted = dict(wanted) if wanted else dict(self.installation_permissions)
        return httpx.Response(201, json={"token": JOB_TOKEN, "expires_at": self.job_token_ttl, "permissions": granted,
                                         "repositories": [{"name": n} for n in repos]})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def paths(self, method: str = "") -> list[str]:
        return [r.method + " " + r.url.path for r in self.requests if method == "" or r.method == method]


def make_client(fake: FakeGitHub, clock: Callable[[], float] | None = None):
    from ticket_runner.services.github_app import GitHubApp, clear_token_cache

    clear_token_cache()
    kwargs = {"clock": clock} if clock else {}
    return GitHubApp(APP_ID, app_key()[0], API, SLUG, transport=fake.transport(), **kwargs)


def repo_routes(repo: str = "acme/shop", files: dict[str, str] | None = None, branch: str = "main",
                installed: bool = True, tree: list[dict] | None = None) -> dict[str, Any]:
    """Routes for a repository with the App installed (or not) and these files on branch."""
    routes: dict[str, Any] = {
        f"GET /repos/{repo}": {"id": 1, "full_name": repo, "default_branch": branch, "private": True, "archived": False},
    }
    if installed:
        routes[f"GET /repos/{repo}/installation"] = {"id": INSTALLATION, "account": {"login": repo.split("/")[0]},
                                                    "repository_selection": "selected", "app_id": int(APP_ID),
                                                    "permissions": dict(WRITE_PERMISSIONS)}
    for path, text in (files or {}).items():
        routes[f"GET /repos/{repo}/contents/{path}"] = contents(path, text)
    listing = tree if tree is not None else [
        {"path": path, "type": "blob", "size": len(text.encode()), "sha": "sha-" + path}
        for path, text in (files or {}).items()
    ]
    routes[f"GET /repos/{repo}/git/trees/{branch}"] = {"sha": "tree-sha", "truncated": False, "tree": listing}
    routes[f"GET /repos/{repo}/commits/{branch}"] = {"sha": "commit-" + branch}
    return routes


@pytest.fixture
def app_env(monkeypatch):
    """The App configured from the environment, talking to a FakeGitHub. Returns the fake (set its routes)."""
    from ticket_runner.services import github_app

    fake = FakeGitHub()
    monkeypatch.setenv("GITHUB_APP_ID", APP_ID)
    monkeypatch.setenv("GITHUB_APP_SLUG", SLUG)
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", app_key()[0])
    monkeypatch.setenv("GITHUB_API_URL", API)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "hook-secret")
    monkeypatch.setattr(github_app, "TRANSPORT", fake.transport())
    github_app.clear_token_cache()
    return fake


def signed(body: dict | bytes, secret: str = "hook-secret") -> tuple[bytes, str]:
    import hashlib
    import hmac

    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return raw, "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
