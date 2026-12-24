"""API tokens (bearer auth for the trun CLI) and the device login that issues them."""

from __future__ import annotations

import hashlib
import re

from fastapi.testclient import TestClient

from ticket_runner.db import memory_db, open_database

from _api_fixtures import (  # noqa: F401 (fixtures)
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)


def token_rows() -> list[dict]:
    db = open_database()
    try:
        return db.execute("SELECT * FROM api_tokens ORDER BY id").fetchall()
    finally:
        db.close()


def bare(client: TestClient) -> TestClient:
    """A client with no cookies, as the trun CLI is."""
    return TestClient(client.app)


def test_create_use_and_revoke_a_token(client, monkeypatch):
    h = login_as(client, monkeypatch, "alice", 11)
    assert client.post("/api/tokens", json={"machine": ""}, headers=h).json()["error"] == "Name the machine this token is for."
    r = client.post("/api/tokens", json={"machine": "alice-laptop"}, headers=h)
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    assert re.fullmatch(r"tr_[A-Za-z0-9_-]{40}", token)
    assert r.json()["api_token"]["prefix"] == token[:8] and r.json()["api_token"]["machine"] == "alice-laptop"

    # Stored: the hash and the prefix, never the token.
    rows = token_rows()
    assert len(rows) == 1
    assert rows[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest() and rows[0]["prefix"] == token[:8]
    assert all(token not in str(v) for v in rows[0].values())
    listed = client.get("/api/tokens").json()["tokens"]
    assert listed[0]["prefix"] == token[:8] and "token" not in listed[0] and "token_hash" not in listed[0]

    # Bearer: acts as Alice, with no cookie and no CSRF header, and sets no cookie.
    cli = bare(client)
    auth = {"Authorization": "Bearer " + token}
    r = cli.get("/api/session", headers=auth)
    assert r.json()["user"]["login"] == "alice" and "set-cookie" not in r.headers
    assert cli.get("/api/projects", headers=auth).status_code == 200
    r = cli.post("/api/tokens", json={"machine": "second"}, headers=auth)
    assert r.status_code == 403 and r.json()["error"] == "Do this in the browser."
    r = client.post("/api/tokens", json={"machine": "second"}, headers=h)
    assert r.status_code == 201
    assert token_rows()[0]["last_used_at"] != ""

    # Revoked: 401 from then on. Another user cannot revoke it.
    bob = new_client(client)
    bh = login_as(bob, monkeypatch, "bob", 12)
    token_id = rows[0]["id"]
    assert bob.delete(f"/api/tokens/{token_id}", headers=bh).json()["error"] == "That token does not exist."
    assert client.delete(f"/api/tokens/{token_id}", headers=h).status_code == 200
    r = cli.get("/api/projects", headers=auth)
    assert r.status_code == 401
    assert [t["machine"] for t in client.get("/api/tokens").json()["tokens"]] == ["second"]


def test_unknown_bearer_is_401_even_with_a_cookie(client, monkeypatch):
    login_as(client, monkeypatch, "alice", 11)
    for value in ("Bearer tr_" + "x" * 40, "Bearer nope", "bearer "):
        r = client.get("/api/projects", headers={"Authorization": value})
        assert r.status_code == 401, value
    assert client.get("/api/projects").status_code == 200  # the cookie alone still works


def test_cookie_requests_still_need_csrf(client, monkeypatch):
    login_as(client, monkeypatch, "alice", 11)
    r = client.post("/api/tokens", json={"machine": "m"})
    assert r.status_code == 403 and r.json()["error"] == "The form expired. Try again."


def test_bearer_follows_the_users_roles(client, monkeypatch):
    admin = client
    ah = sign_in(admin)
    pid = make_project(admin, ah)
    alice = new_client(client)
    alh = login_as(alice, monkeypatch, "alice", 11)
    join_and_approve(alice, alh, admin, ah, pid)
    token = alice.post("/api/tokens", json={"machine": "m"}, headers=alh).json()["token"]
    cli = bare(client)
    auth = {"Authorization": "Bearer " + token}
    assert cli.get(f"/api/projects/{pid}/board", headers=auth).json()["role"] == "member"
    r = cli.post(f"/api/projects/{pid}/tickets", json={"summary": "x"}, headers=auth)
    assert r.status_code == 202 and r.json()["proposal"]["via"] == "agent"
    assert cli.post(f"/api/projects/{pid}/start", headers=auth).status_code == 403
    assert cli.get("/api/admin/requests", headers=auth).status_code == 403


def test_last_used_is_written_at_most_once_a_minute():
    from ticket_runner.services.tokens import create_token, user_for_token

    db = memory_db()
    db.execute("INSERT INTO users (login, role, created_at) VALUES ('a', 'user', 'x')")
    row, token = create_token(db, 1, "m")
    assert user_for_token(db, token, now=1_000_000)["login"] == "a"
    first = db.execute("SELECT last_used_at FROM api_tokens").fetchone()["last_used_at"]
    user_for_token(db, token, now=1_000_030)
    assert db.execute("SELECT last_used_at FROM api_tokens").fetchone()["last_used_at"] == first
    user_for_token(db, token, now=1_000_061)
    assert db.execute("SELECT last_used_at FROM api_tokens").fetchone()["last_used_at"] != first
    assert user_for_token(db, token[:-1] + ("A" if token[-1] != "A" else "B")) is None


def test_device_login_start_pending_approve_issue_once(client, monkeypatch):
    cli = bare(client)
    r = cli.post("/api/device/start", json={"machine": "alice-laptop"})
    assert r.status_code == 200, r.text
    started = r.json()
    assert re.fullmatch(r"[A-HJKMNP-Z2-9]{4}-[A-HJKMNP-Z2-9]{4}", started["user_code"])
    assert started["verification_url"] == "https://tickets.example.com/device"
    assert started["interval"] == 5 and started["expires_in"] == 600
    device_code = started["device_code"]
    db = open_database()
    stored = db.execute("SELECT * FROM device_codes").fetchone()
    db.close()
    assert stored["device_code_hash"] == hashlib.sha256(device_code.encode()).hexdigest()
    assert device_code not in str(stored.values())

    assert cli.post("/api/device/token", json={"device_code": device_code}).json() == {"status": "pending"}

    # The person signs in on the web, looks the code up, and approves it.
    h = login_as(client, monkeypatch, "alice", 11)
    assert cli.get("/api/device", params={"user_code": started["user_code"]}).status_code == 401
    code_typed = started["user_code"].lower().replace("-", " ")
    seen = client.get("/api/device", params={"user_code": code_typed}).json()
    assert seen["machine"] == "alice-laptop" and seen["approved"] is False
    assert client.post("/api/device/approve", json={"user_code": "ZZZZ-ZZZZ"}, headers=h).status_code == 400
    assert client.post("/api/device/approve", json={"user_code": started["user_code"]}).status_code == 403  # CSRF
    r = client.post("/api/device/approve", json={"user_code": code_typed}, headers=h)
    assert r.status_code == 200 and r.json()["machine"] == "alice-laptop"
    assert client.post("/api/device/approve", json={"user_code": code_typed}, headers=h).json()["error"] == \
        "That code is already approved."

    issued = cli.post("/api/device/token", json={"device_code": device_code}).json()
    assert issued["status"] == "ok" and issued["user"]["login"] == "alice"
    assert re.fullmatch(r"tr_[A-Za-z0-9_-]{40}", issued["token"])
    assert [t["machine"] for t in client.get("/api/tokens").json()["tokens"]] == ["alice-laptop"]
    assert cli.get("/api/session", headers={"Authorization": "Bearer " + issued["token"]}).json()["user"]["login"] == "alice"
    # Once only.
    assert cli.post("/api/device/token", json={"device_code": device_code}).json() == {"status": "expired"}
    assert cli.post("/api/device/token", json={"device_code": "made-up"}).json() == {"status": "expired"}
    assert len(token_rows()) == 1


def test_device_code_expires():
    from ticket_runner.services.tokens import device_approve, device_poll, device_start

    db = memory_db()
    db.execute("INSERT INTO users (login, role, created_at) VALUES ('a', 'user', 'x')")
    started = device_start(db, "box", now=1_000_000)
    assert device_poll(db, started["device_code"], now=1_000_100) == {"status": "pending"}
    assert device_poll(db, started["device_code"], now=1_000_600) == {"status": "expired"}
    try:
        device_approve(db, started["user_code"], 1, now=1_000_601)
        raise AssertionError("an expired code was approved")
    except ValueError as e:
        assert "expired" in str(e)
    # Approved in time, but collected too late: still expired, and no token is made.
    started = device_start(db, "box", now=2_000_000)
    device_approve(db, started["user_code"], 1, now=2_000_010)
    assert device_poll(db, started["device_code"], now=2_000_700) == {"status": "expired"}
    assert db.execute("SELECT COUNT(*) AS n FROM api_tokens").fetchone()["n"] == 0


def test_device_start_is_rate_limited_per_address(client):
    cli = bare(client)
    codes = [cli.post("/api/device/start", json={"machine": "m"}).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    assert cli.post("/api/device/start", json={"machine": ""}).status_code == 429


def _req(peer: str, xff: list[str] | None = None):
    from starlette.requests import Request

    headers = [(b"x-forwarded-for", v.encode()) for v in (xff or [])]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers, "client": (peer, 1234)})


def test_client_address_trusts_only_listed_proxies():
    from ticket_runner.api.deps import client_address, trusted_proxies

    nets = trusted_proxies("127.0.0.1, 10.0.0.0/8, ::1, not-an-ip")
    assert len(nets) == 3
    # No proxies configured: the header is never read.
    assert client_address(_req("127.0.0.1", ["6.6.6.6"]), proxies=[]) == "127.0.0.1"
    # An untrusted peer cannot spoof its address.
    assert client_address(_req("203.0.113.9", ["6.6.6.6"]), proxies=nets) == "203.0.113.9"
    # Behind a trusted proxy: the right-most untrusted hop; what the client put on the left is ignored.
    assert client_address(_req("127.0.0.1", ["6.6.6.6, 198.51.100.7"]), proxies=nets) == "198.51.100.7"
    assert client_address(_req("127.0.0.1", ["6.6.6.6, 198.51.100.7, 10.1.2.3"]), proxies=nets) == "198.51.100.7"
    assert client_address(_req("::1", ["6.6.6.6", "198.51.100.8 , 10.0.0.2"]), proxies=nets) == "198.51.100.8"
    # Every hop trusted: the left-most; no header at all: the peer.
    assert client_address(_req("127.0.0.1", ["10.0.0.5, 10.0.0.6"]), proxies=nets) == "10.0.0.5"
    assert client_address(_req("127.0.0.1"), proxies=nets) == "127.0.0.1"


def test_device_start_limit_per_forwarded_address(client, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.0/8")
    cli = TestClient(client.app, client=("127.0.0.1", 50000))
    one = {"X-Forwarded-For": "198.51.100.1"}
    codes = [cli.post("/api/device/start", json={"machine": "m"}, headers=one).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    # Another client behind the same proxy has its own limit; a spoofed left entry does not help the first.
    assert cli.post("/api/device/start", json={"machine": "m"}, headers={"X-Forwarded-For": "198.51.100.2"}).status_code == 200
    spoof = {"X-Forwarded-For": "1.2.3.4, 198.51.100.1"}
    assert cli.post("/api/device/start", json={"machine": "m"}, headers=spoof).status_code == 429
