"""Shared pieces of the API tests: a temp app (database, data folders, settings) and ways to sign in.

GitHub is never called: `github_login` replaces services.users.github_identity for the callback."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

ADMIN_LOGIN = "boss"
CHECKOUT = Path(__file__).resolve().parents[2]


@pytest.fixture
def env(tmp_path, monkeypatch, pg_database):
    """A temp app root, database (pg_database: DATABASE_URL) and data folders. Nothing touches the checkout's data/ or its runner."""
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    for name in ("docs", "templates"):
        src = CHECKOUT / name
        if src.exists() and not (root / name).exists():
            os.symlink(src, root / name)
    values = {
        "TICKET_RUNNER_ROOT": str(root),
        "APP_USERNAME": "u",
        "APP_PASSWORD": "p",
        "SECRET_KEY": "test-secret-" + "x" * 32,
        "PROJECT_STORAGE": str(tmp_path / "storage"),
        "DRAFTS_DIR": str(tmp_path / "drafts"),
        "RUNNER_PID_PATH": str(tmp_path / "runner.pid"),
        "RUNNER_LOG_PATH": str(tmp_path / "runner.log"),
        "RUNNER_STAMP_PATH": str(tmp_path / "runner.stamp"),
        "UNSTICK_PID_PATH": str(tmp_path / "unstick.pid"),
        "UNSTICK_LOG_PATH": str(tmp_path / "unstick.log"),
        "SERVER_SESSION_PATH": str(tmp_path / "server.session"),
        "GITHUB_CLIENT_ID": "client-id",
        "GITHUB_CLIENT_SECRET": "client-secret",
        "PUBLIC_URL": "https://tickets.example.com/",
        "ADMIN_GITHUB_LOGINS": ADMIN_LOGIN + ", Other-Admin",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return tmp_path


@pytest.fixture
def client(env):
    from ticket_runner.api.app import create_app

    with TestClient(create_app()) as c:
        yield c


def new_client(client: TestClient) -> TestClient:
    """Another browser on the same app (its own cookies)."""
    return TestClient(client.app)


def csrf(client: TestClient) -> str:
    return client.get("/api/session").json()["csrf"]


def sign_in(client: TestClient) -> dict:
    """The break-glass password login (a local admin). Returns the headers for later changes."""
    token = csrf(client)
    r = client.post("/api/session/login", json={"username": "u", "password": "p"}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["signed_in"] is True
    return {"X-CSRF-Token": body["csrf"]}


def identity(login: str, github_id: int, name: str = "") -> dict:
    return {"id": github_id, "login": login, "name": name or login.title(),
            "avatar_url": f"https://avatars.githubusercontent.com/u/{github_id}"}


def github_login(client: TestClient, monkeypatch, who: dict, next: str = "/"):
    """Sign in through /api/auth/github/start and /callback with a stubbed GitHub. Returns the callback response."""
    from ticket_runner.services import users

    seen: dict = {}

    def fake_identity(code: str, redirect_uri: str, transport=None) -> dict:
        seen["code"], seen["redirect_uri"] = code, redirect_uri
        return who

    monkeypatch.setattr(users, "github_identity", fake_identity)
    r = client.get("/api/auth/github/start", params={"next": next}, follow_redirects=False)
    assert r.status_code == 303, r.text
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    r = client.get("/api/auth/github/callback", params={"code": "the-code", "state": state}, follow_redirects=False)
    r.seen = seen  # type: ignore[attr-defined]
    return r


def login_as(client: TestClient, monkeypatch, login: str, github_id: int) -> dict:
    """A GitHub user signed in on this client. Returns the CSRF headers."""
    r = github_login(client, monkeypatch, identity(login, github_id))
    assert r.status_code == 303 and r.headers["location"] == "/", r.text
    state = client.get("/api/session").json()
    assert state["signed_in"] and state["user"]["login"] == login
    return {"X-CSRF-Token": state["csrf"]}


def make_project(client: TestClient, h: dict, **fields) -> int:
    body = {"name": "Alpha", "directory": "", "base_branch": "main", "key_prefix": "A", **fields}
    r = client.post("/api/projects", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["project"]["id"]


def join_and_approve(member: TestClient, mh: dict, admin: TestClient, ah: dict, project_id: int, role: str = "member") -> int:
    """member asks to join, the admin approves (and makes them owner when role="owner"). Returns the user id."""
    r = member.post(f"/api/projects/{project_id}/join", json={"note": "Let me in."}, headers=mh)
    assert r.status_code == 201, r.text
    request_id = r.json()["membership"]["id"]
    assert admin.post(f"/api/admin/requests/{request_id}/approve", json={}, headers=ah).status_code == 200
    user_id = member.get("/api/session").json()["user"]["id"]
    if role == "owner":
        r = admin.put(f"/api/projects/{project_id}/members/{user_id}", json={"role": "owner"}, headers=ah)
        assert r.status_code == 200, r.text
    return user_id
