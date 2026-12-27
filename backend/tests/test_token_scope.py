"""A trun token cannot do the browser-only actions, token writes in a shared project become proposals,
and a token unused for 30 days stops working."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from ticket_runner.db import open_database
from ticket_runner.services.tokens import IDLE_SECONDS, create_token, user_for_token

from _api_fixtures import (  # noqa: F401
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)

BROWSER = "Do this in the browser."
SENT = "Sent to the project owners for approval."


def bare(client: TestClient) -> TestClient:
    return TestClient(client.app)


def token_for(client: TestClient, headers: dict, machine: str = "laptop") -> str:
    r = client.post("/api/tokens", json={"machine": machine}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": "Bearer " + token}


def setup_team(client, monkeypatch):
    admin = client
    ah = sign_in(admin)
    pid = make_project(admin, ah, name="Alpha", key_prefix="A")
    olive, alice = new_client(client), new_client(client)
    oh = login_as(olive, monkeypatch, "olive", 21)
    alh = login_as(alice, monkeypatch, "alice", 22)
    join_and_approve(olive, oh, admin, ah, pid, role="owner")
    join_and_approve(alice, alh, admin, ah, pid)
    r = olive.post(f"/api/projects/{pid}/tickets", json={"summary": "First"}, headers=oh)
    assert r.status_code == 201, r.text
    r = olive.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "It works."}, headers=oh)
    assert r.status_code == 201, r.text
    pending = new_client(client)
    ph = login_as(pending, monkeypatch, "pat", 23)
    jr = pending.post(f"/api/projects/{pid}/join", json={"note": "Please."}, headers=ph)
    assert jr.status_code == 201, jr.text
    return {
        "admin": admin, "ah": ah, "pid": pid,
        "olive": olive, "oh": oh, "alice": alice, "alh": alh,
        "olive_token": token_for(olive, oh, "olive-laptop"),
        "admin_token": token_for(admin, ah, "admin-laptop"),
        "request_id": jr.json()["membership"]["id"],
        "alice_id": alice.get("/api/session").json()["user"]["id"],
        "ticket": r.json()["id"] if "id" in r.json() else "FR-01",
    }


def test_rule1_routes_refuse_a_token_and_accept_a_session(client, monkeypatch):
    team = setup_team(client, monkeypatch)
    pid, ah, oh = team["pid"], team["ah"], team["oh"]
    cli = bare(client)
    owner = auth(team["olive_token"])
    admin = auth(team["admin_token"])
    req = team["request_id"]
    alice_id = team["alice_id"]

    refused = [
        (cli.post, f"/api/projects/{pid}/requests/{req}/approve", owner, {"json": {}}),
        (cli.post, f"/api/projects/{pid}/requests/{req}/reject", owner, {"json": {}}),
        (cli.put, f"/api/projects/{pid}/members/{alice_id}", admin, {"json": {"role": "owner"}}),
        (cli.delete, f"/api/projects/{pid}/members/{alice_id}", admin, {}),
        (cli.put, f"/api/projects/{pid}", owner, {"json": {"base_branch": "develop", "github_repo": "acme/other"}}),
        (cli.put, f"/api/projects/{pid}/budget", owner, {"json": {"max_tokens": 1000, "period": "week", "timezone": "UTC"}}),
        (cli.put, f"/api/projects/{pid}/public-board", owner, {"json": {"enabled": True}}),
        (cli.post, f"/api/projects/{pid}/share-link", owner, {}),
        (cli.delete, f"/api/projects/{pid}", admin, {}),
        (cli.post, f"/api/projects/{pid}/documents", owner, {"json": {"role": "skill", "title": "S", "body": "B"}}),
        (cli.put, f"/api/projects/{pid}/style", owner, {"json": {"style": "<p>x</p>"}}),
        (cli.delete, f"/api/projects/{pid}/style", owner, {}),
        (cli.post, f"/api/projects/{pid}/design", owner, {"json": {"theme": "clean-light"}}),
        (cli.post, f"/api/projects/{pid}/design/skip", owner, {}),
        (cli.delete, f"/api/projects/{pid}/design/skip", owner, {}),
        (cli.get, "/api/tokens", owner, {}),
        (cli.post, "/api/tokens", owner, {"json": {"machine": "other"}}),
        (cli.get, "/api/admin/requests", admin, {}),
        (cli.post, f"/api/admin/requests/{req}/approve", admin, {"json": {}}),
        (cli.post, f"/api/admin/requests/{req}/reject", admin, {"json": {}}),
        (cli.post, "/api/projects", admin, {"json": {"name": "Nope", "key_prefix": "N"}}),
    ]
    for method, path, headers, kwargs in refused:
        r = method(path, headers=headers, **kwargs)
        assert r.status_code == 403, (path, r.status_code, r.text)
        assert r.json()["error"] == BROWSER, path

    second = team["olive"].post("/api/tokens", json={"machine": "other"}, headers=oh)
    assert second.status_code == 201, second.text
    other_id = second.json()["api_token"]["id"]
    r = cli.delete(f"/api/tokens/{other_id}", headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    assert team["olive"].delete(f"/api/tokens/{other_id}", headers=oh).status_code == 200

    # Session still works for the same writes.
    assert team["olive"].put(f"/api/projects/{pid}", json={"name": "Alpha 2"}, headers=oh).status_code == 200
    assert team["olive"].put(f"/api/projects/{pid}/budget",
                             json={"max_tokens": 1000, "period": "week", "timezone": "UTC"}, headers=oh).status_code == 200
    assert team["olive"].put(f"/api/projects/{pid}/public-board", json={"enabled": False}, headers=oh).status_code == 200
    assert team["olive"].post(f"/api/projects/{pid}/share-link", headers=oh).status_code == 200
    assert team["olive"].post(f"/api/projects/{pid}/share-link/replace", headers=oh).status_code == 200
    r = cli.post(f"/api/projects/{pid}/share-link/replace", headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    r = cli.delete(f"/api/projects/{pid}/share-link", headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    assert team["olive"].delete(f"/api/projects/{pid}/share-link", headers=oh).status_code == 200
    refused_add = team["olive"].post(f"/api/projects/{pid}/documents",
                                     json={"role": "knowledge", "title": "K", "body": "Body"}, headers=oh)
    assert refused_add.status_code == 400
    from ticket_runner.services.projects import save_project_document

    db = open_database()
    doc_id = save_project_document(db, pid, 0, "knowledge", "K", "Body")
    db.close()
    r = cli.put(f"/api/projects/{pid}/documents/{doc_id}",
                json={"role": "knowledge", "title": "K2", "body": "Body"}, headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    r = cli.delete(f"/api/projects/{pid}/documents/{doc_id}?confirm=1", headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    assert team["olive"].put(f"/api/projects/{pid}/documents/{doc_id}",
                             json={"role": "knowledge", "title": "K2", "body": "Body"}, headers=oh).status_code == 200
    assert team["olive"].delete(f"/api/projects/{pid}/documents/{doc_id}?confirm=1", headers=oh).status_code == 200
    assert team["olive"].put(f"/api/projects/{pid}/style", json={"style": "<p>ok</p>"}, headers=oh).status_code == 200
    assert team["olive"].delete(f"/api/projects/{pid}/style", headers=oh).status_code == 200
    assert team["olive"].post(f"/api/projects/{pid}/design/skip", headers=oh).status_code == 200
    assert team["olive"].delete(f"/api/projects/{pid}/design/skip", headers=oh).status_code == 200
    assert team["admin"].get("/api/admin/requests").status_code == 200
    created = team["admin"].post("/api/projects", json={"name": "From browser", "key_prefix": "B"}, headers=ah)
    assert created.status_code == 201, created.text
    empty = created.json()["project"]["id"]
    assert team["admin"].delete(f"/api/projects/{empty}?confirm=1", headers=ah).status_code == 200
    assert team["olive"].post(f"/api/projects/{pid}/requests/{req}/reject", json={}, headers=oh).status_code == 200
    assert team["admin"].put(f"/api/projects/{pid}/members/{alice_id}", json={"role": "owner"}, headers=ah).status_code == 200
    assert team["admin"].delete(f"/api/projects/{pid}/members/{alice_id}", headers=ah).status_code == 200


def test_token_may_revoke_itself(client, monkeypatch):
    h = login_as(client, monkeypatch, "alice", 11)
    token = token_for(client, h)
    listed = client.get("/api/tokens").json()["tokens"]
    token_id = listed[0]["id"]
    cli = bare(client)
    r = cli.delete(f"/api/tokens/{token_id}", headers=auth(token))
    assert r.status_code == 200, r.text
    assert cli.get("/api/projects", headers=auth(token)).status_code == 401


def test_token_ticket_in_two_member_project_is_a_proposal(client, monkeypatch):
    team = setup_team(client, monkeypatch)
    pid = team["pid"]
    cli = bare(client)
    owner = auth(team["olive_token"])
    r = cli.post(f"/api/projects/{pid}/tickets", json={"summary": "From the agent"}, headers=owner)
    assert r.status_code == 202, r.text
    assert r.json()["notice"] == SENT and r.json()["proposal"]["via"] == "agent"
    board = team["olive"].get(f"/api/projects/{pid}/board").json()
    keys = [t["summary"] for col in board["columns"] for t in col["tickets"]]
    assert "From the agent" not in keys
    r = cli.put("/api/tickets/A-1", json={"summary": "Edited by agent", "description": "", "status": "todo"}, headers=owner)
    assert r.status_code == 202, r.text
    db = open_database()
    try:
        db.execute("UPDATE tickets SET status = 'need_help', help_note = 'stuck' WHERE ticket_key = 'A-1'")
    finally:
        db.close()
    r = cli.post("/api/tickets/A-1/requeue", json={"answer": "Try the other API."}, headers=owner)
    assert r.status_code == 202, r.text
    assert r.json()["proposal"]["kind"] == "ticket_requeue"
    assert team["olive"].get("/api/tickets/A-1").json()["ticket"]["status"] == "need_help"
    r = cli.post("/api/tickets/A-1/human-approve", json={}, headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    r = cli.post(f"/api/projects/{pid}/drafts/1/accept", headers=owner)
    assert r.status_code == 403 and r.json()["error"] == BROWSER
    r = cli.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "Also this."}, headers=owner)
    assert r.status_code == 202, r.text
    # An owner still approves in the browser.
    proposal_id = r.json()["proposal"]["id"]
    assert cli.post(f"/api/proposals/{proposal_id}/approve", json={}, headers=owner).status_code == 403
    assert team["olive"].post(f"/api/proposals/{proposal_id}/approve", json={}, headers=team["oh"]).status_code == 200


def test_token_ticket_in_one_member_project_is_created(client, monkeypatch):
    admin_h = sign_in(client)
    pid = make_project(client, admin_h, name="Solo", key_prefix="O")
    solo = new_client(client)
    sh = login_as(solo, monkeypatch, "solo", 31)
    join_and_approve(solo, sh, client, admin_h, pid, role="owner")
    # The admin who created the project is also a member: leave only solo, so the project has one member.
    db = open_database()
    try:
        solo_id = solo.get("/api/session").json()["user"]["id"]
        db.execute("DELETE FROM project_members WHERE project_id = :p AND user_id != :u", {"p": pid, "u": solo_id})
    finally:
        db.close()
    token = token_for(solo, sh)
    r = bare(client).post(f"/api/projects/{pid}/tickets", json={"summary": "Just me"}, headers=auth(token))
    assert r.status_code == 201, r.text
    assert r.json()["key"].startswith("O-")
    key = r.json()["key"]
    db = open_database()
    try:
        db.execute("UPDATE tickets SET status = 'need_help', help_note = 'stuck' WHERE ticket_key = :k", {"k": key})
    finally:
        db.close()
    r = bare(client).post(f"/api/tickets/{key}/requeue", json={"answer": "Go on."}, headers=auth(token))
    assert r.status_code == 200, r.text


def test_agents_direct_setting_lets_an_owners_token_write(client, monkeypatch):
    team = setup_team(client, monkeypatch)
    pid, oh = team["pid"], team["oh"]
    r = team["olive"].put(f"/api/projects/{pid}", json={"agents_direct": True}, headers=oh)
    assert r.status_code == 200, r.text
    assert r.json()["project"]["agents_direct"] is True
    cli = bare(client)
    r = cli.post(f"/api/projects/{pid}/tickets", json={"summary": "Direct"}, headers=auth(team["olive_token"]))
    assert r.status_code == 201, r.text
    assert r.json()["key"].startswith("A-")


def test_token_unused_for_30_days_is_refused_a_used_one_is_not():
    db = open_database()
    try:
        db.execute("INSERT INTO users (login, role, created_at) VALUES ('a', 'user', 'x')")
        row, token = create_token(db, 1, "m")
        created = datetime.fromisoformat(str(row["created_at"])).timestamp()
        assert user_for_token(db, token, now=created + 60)["login"] == "a"
        used = db.execute("SELECT last_used_at FROM api_tokens WHERE id = :id", {"id": int(row["id"])}).fetchone()
        last = datetime.fromisoformat(str(used["last_used_at"])).timestamp()
        assert user_for_token(db, token, now=last + 10 * 24 * 3600)["login"] == "a"
        now = last + IDLE_SECONDS + 20
        stale_at = datetime.fromtimestamp(now - IDLE_SECONDS - 10, timezone.utc).isoformat()
        db.execute("UPDATE api_tokens SET last_used_at = :t WHERE id = :id", {"t": stale_at, "id": int(row["id"])})
        assert user_for_token(db, token, now=now) is None
        _, unused = create_token(db, 1, "old")
        later = datetime.now(timezone.utc).timestamp() + IDLE_SECONDS + 10
        assert user_for_token(db, unused, now=later) is None
    finally:
        db.close()


def test_tokens_page_lists_last_used_and_address(client, monkeypatch):
    h = login_as(client, monkeypatch, "alice", 11)
    token = token_for(client, h)
    cli = TestClient(client.app, client=("203.0.113.9", 50000))
    assert cli.get("/api/projects", headers=auth(token)).status_code == 200
    listed = client.get("/api/tokens").json()["tokens"]
    assert listed[0]["last_used_at"] != ""
    assert listed[0]["last_used_address"] == "203.0.113.9"


def test_expired_token_asks_to_login_again(client, monkeypatch):
    h = login_as(client, monkeypatch, "alice", 11)
    token = token_for(client, h)
    db = open_database()
    try:
        old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
        db.execute("UPDATE api_tokens SET created_at = :t, last_used_at = :t", {"t": old})
    finally:
        db.close()
    r = bare(client).get("/api/projects", headers=auth(token))
    assert r.status_code == 401
    assert "trun login" in r.json()["error"]
