"""Signing in: GitHub OAuth (with GitHub stubbed), the break-glass password login, and the session."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from ticket_runner.db import open_database

from _api_fixtures import (  # noqa: F401 (fixtures)
    ADMIN_LOGIN,
    client,
    env,
    github_login,
    identity,
    new_client,
    sign_in,
)


def users_rows() -> list[dict]:
    db = open_database()
    try:
        return db.execute("SELECT * FROM users ORDER BY id").fetchall()
    finally:
        db.close()


def test_start_redirects_to_github_with_state_and_read_user_scope(client):
    r = client.get("/api/auth/github/start", params={"next": "/projects/3/board"}, follow_redirects=False)
    assert r.status_code == 303
    url = urlparse(r.headers["location"])
    assert (url.scheme, url.netloc, url.path) == ("https", "github.com", "/login/oauth/authorize")
    query = parse_qs(url.query)
    assert query["client_id"] == ["client-id"] and query["scope"] == ["read:user"]
    assert query["redirect_uri"] == ["https://tickets.example.com/api/auth/github/callback"]
    assert len(query["state"][0]) >= 24


def test_callback_creates_the_user_and_goes_to_next(client, monkeypatch):
    r = github_login(client, monkeypatch, identity("alice", 101, "Alice A"), next="/projects/3/board?epic=E1")
    assert r.status_code == 303 and r.headers["location"] == "/projects/3/board?epic=E1"
    assert r.seen == {"code": "the-code", "redirect_uri": "https://tickets.example.com/api/auth/github/callback"}
    state = client.get("/api/session").json()
    assert state["signed_in"] is True and state["github_enabled"] is True and state["password_enabled"] is True
    assert state["user"]["login"] == "alice" and state["user"]["name"] == "Alice A" and state["user"]["role"] == "user"
    assert state["user"]["avatar_url"].endswith("/101") and state["memberships"] == []
    rows = users_rows()
    assert len(rows) == 1 and rows[0]["github_id"] == 101 and rows[0]["last_login_at"] != ""

    # Signing in again updates the same row, matched by GitHub id even after a rename.
    other = new_client(client)
    github_login(other, monkeypatch, identity("alice-renamed", 101))
    rows = users_rows()
    assert len(rows) == 1 and rows[0]["login"] == "alice-renamed"


def test_a_bad_or_missing_state_is_refused(client, monkeypatch):
    from ticket_runner.services import users

    monkeypatch.setattr(users, "github_identity", lambda code, uri, transport=None: identity("mallory", 666))
    # No start: no state in the session.
    r = client.get("/api/auth/github/callback", params={"code": "c", "state": "forged"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?error=")
    # A start, but the wrong state.
    client.get("/api/auth/github/start", follow_redirects=False)
    r = client.get("/api/auth/github/callback", params={"code": "c", "state": "forged"}, follow_redirects=False)
    assert r.headers["location"] == "/login?error=The+sign-in+expired.+Try+again."
    # GitHub sent the person back with an error (they cancelled).
    start = client.get("/api/auth/github/start", follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    r = client.get("/api/auth/github/callback", params={"error": "access_denied", "state": state}, follow_redirects=False)
    assert r.headers["location"].startswith("/login?error=")
    # The state is used once.
    r = client.get("/api/auth/github/callback", params={"code": "c", "state": state}, follow_redirects=False)
    assert r.headers["location"].startswith("/login?error=")
    assert users_rows() == [] and client.get("/api/session").json()["signed_in"] is False


@pytest.mark.parametrize("next_value", [
    "https://evil.example/x", "//evil.example/x", "/\\evil.example", "evil", "/api/session", "javascript:alert(1)",
])
def test_next_is_same_origin_only(client, monkeypatch, next_value):
    r = github_login(client, monkeypatch, identity("alice", 101), next=next_value)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_admin_comes_from_the_env_and_is_checked_at_every_login(client, monkeypatch):
    github_login(client, monkeypatch, identity(ADMIN_LOGIN, 1))
    assert client.get("/api/session").json()["user"]["role"] == "admin"
    other = new_client(client)
    github_login(other, monkeypatch, identity("other-admin", 2))  # the env lists "Other-Admin": case does not matter
    assert other.get("/api/session").json()["user"]["role"] == "admin"
    monkeypatch.setenv("ADMIN_GITHUB_LOGINS", "someone-else")
    again = new_client(client)
    github_login(again, monkeypatch, identity(ADMIN_LOGIN, 1))
    assert again.get("/api/session").json()["user"]["role"] == "user"


def test_github_identity_exchanges_the_code_then_reads_the_user(monkeypatch):
    """The real exchange, against a mock transport: no network."""
    from ticket_runner.services.users import github_identity

    monkeypatch.setenv("GITHUB_CLIENT_ID", "cid")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "csecret")

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "gho_x", "token_type": "bearer", "scope": "read:user"})
        if request.url.path == "/user":
            assert request.headers["authorization"] == "Bearer gho_x"
            return httpx.Response(200, json={"id": 7, "login": "octo", "name": None, "avatar_url": "https://a/7", "email": "x"})
        return httpx.Response(404)

    got = github_identity("abc", "https://t/cb", transport=httpx.MockTransport(handler))
    assert got == {"id": 7, "login": "octo", "name": None, "avatar_url": "https://a/7", "email": "x"}
    assert [c.url.host for c in calls] == ["github.com", "api.github.com"]
    sent = parse_qs(calls[0].content.decode())
    assert sent["code"] == ["abc"] and sent["client_id"] == ["cid"] and sent["client_secret"] == ["csecret"]

    refused = httpx.MockTransport(lambda request: httpx.Response(200, json={"error": "bad_verification_code"}))
    with pytest.raises(ValueError):
        github_identity("abc", "https://t/cb", transport=refused)


def test_upsert_github_user_keeps_email_when_github_omits_it():
    from ticket_runner.services.users import upsert_github_user

    db = open_database()
    try:
        upsert_github_user(db, {"id": 42, "login": "keep", "name": "", "avatar_url": "", "email": "keep@example.com"})
        upsert_github_user(db, {"id": 42, "login": "keep", "name": "", "avatar_url": ""})
        row = db.execute("SELECT email FROM users WHERE github_id = 42").fetchone()
        assert row["email"] == "keep@example.com"
    finally:
        db.close()


def test_github_is_off_without_client_settings(client, monkeypatch):
    monkeypatch.delenv("GITHUB_CLIENT_SECRET")
    assert client.get("/api/session").json()["github_enabled"] is False
    r = client.get("/api/auth/github/start", follow_redirects=False)
    assert r.status_code == 404


def test_password_login_is_a_local_admin(client):
    h = sign_in(client)
    state = client.get("/api/session").json()
    assert state["user"]["login"] == "u" and state["user"]["role"] == "admin"
    rows = users_rows()
    assert len(rows) == 1 and rows[0]["github_id"] is None
    # Again: the same row.
    client.post("/api/session/logout", headers=h)
    sign_in(client)
    assert len(users_rows()) == 1


def test_password_login_works_only_when_configured(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "")
    state = client.get("/api/session").json()
    assert state["password_enabled"] is False and state["configured"] is True
    r = client.post("/api/session/login", json={"username": "u", "password": ""}, headers={"X-CSRF-Token": state["csrf"]})
    assert r.status_code == 404 and client.get("/api/session").json()["signed_in"] is False
    monkeypatch.delenv("APP_USERNAME")
    monkeypatch.setenv("APP_PASSWORD", "p")
    r = client.post("/api/session/login", json={"username": "", "password": "p"}, headers={"X-CSRF-Token": state["csrf"]})
    assert r.status_code == 404


def test_a_github_login_that_matches_the_break_glass_name_gets_it(client, monkeypatch):
    sign_in(client)
    other = new_client(client)
    github_login(other, monkeypatch, identity("U", 55))
    logins = sorted(r["login"] for r in users_rows())
    assert logins == ["U", "u~local"]
    # The break-glass login still finds its own row.
    third = new_client(client)
    sign_in(third)
    assert third.get("/api/session").json()["user"]["login"] == "u~local" and len(users_rows()) == 2


def test_a_deleted_user_is_signed_out(client, monkeypatch):
    github_login(client, monkeypatch, identity("alice", 101))
    db = open_database()
    db.execute("DELETE FROM users")
    db.close()
    assert client.get("/api/session").json()["signed_in"] is False
    assert client.get("/api/projects").status_code == 401


def test_session_cookie_holds_only_the_user_id(client, monkeypatch):
    github_login(client, monkeypatch, identity("alice", 101))
    import base64

    payload = client.cookies.get("os_ticket_runner").split(".")[0]
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert isinstance(data["user_id"], int) and "oauth_state" not in data and "user" not in data


# --- the allowlist (ALLOWED_GITHUB_LOGINS) ------------------------------------------------------------------

def test_without_an_allowlist_anyone_with_github_signs_in(client, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ALLOWED_GITHUB_LOGINS", raising=False)
    r = github_login(client, monkeypatch, identity("stranger", 501))
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_the_allowlist_keeps_everyone_else_out(client, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "Alice, @bob")
    r = github_login(client, monkeypatch, identity("stranger", 501))
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert "allowlist" in r.headers["location"]
    assert [u["login"] for u in users_rows() if u["github_id"] == 501] == []  # no account made
    assert github_login(new_client(client), monkeypatch, identity("alice", 502)).headers["location"] == "/"
    assert github_login(new_client(client), monkeypatch, identity("bob", 503)).headers["location"] == "/"
    # The admins are always let in.
    assert github_login(new_client(client), monkeypatch, identity(ADMIN_LOGIN, 504)).headers["location"] == "/"


def test_taking_someone_off_the_allowlist_signs_them_out_and_stops_their_tokens(client, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "alice")
    alice = new_client(client)
    assert github_login(alice, monkeypatch, identity("alice", 502)).headers["location"] == "/"
    csrf = alice.get("/api/session").json()["csrf"]
    token = alice.post("/api/tokens", json={"machine": "laptop"}, headers={"X-CSRF-Token": csrf}).json()["token"]
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "carol")
    assert alice.get("/api/session").json()["signed_in"] is False
    r = new_client(client).get("/api/projects", headers={"Authorization": "Bearer " + token})
    assert r.status_code == 401 and "allowlist" in r.json()["error"]
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "")  # an empty list lets everyone in again
    assert new_client(client).get("/api/projects", headers={"Authorization": "Bearer " + token}).status_code == 200
    # The break-glass admin login never depends on the list.
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "carol")
    admin = new_client(client)
    sign_in(admin)
    assert admin.get("/api/session").json()["signed_in"] is True
