"""Projects and people: who sees which project, who may change it, join requests and owners."""

from __future__ import annotations

import json

import pytest

from ticket_runner.db import open_database

from _api_fixtures import (  # noqa: F401 (fixtures)
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)
from _core_fixtures import sample_work_items
from _github_fixtures import app_env, repo_routes  # noqa: F401 (fixtures)

OWNER_ONLY = "Only a project owner can do this."


@pytest.fixture
def team(client, monkeypatch):
    """An admin (break-glass) with two projects and a ticket on each; Alice is a member of Alpha, Bob an owner
    of Beta, Carol is in no project."""
    admin = client
    ah = sign_in(admin)
    alpha = make_project(admin, ah, name="Alpha", key_prefix="A")
    beta = make_project(admin, ah, name="Beta", key_prefix="B")
    a_key = admin.post(f"/api/projects/{alpha}/tickets", json={"summary": "Alpha one"}, headers=ah).json()["key"]
    b_key = admin.post(f"/api/projects/{beta}/tickets", json={"summary": "Beta one"}, headers=ah).json()["key"]
    alice, bob, carol = new_client(client), new_client(client), new_client(client)
    alh = login_as(alice, monkeypatch, "alice", 11)
    boh = login_as(bob, monkeypatch, "bob", 12)
    cah = login_as(carol, monkeypatch, "carol", 13)
    join_and_approve(alice, alh, admin, ah, alpha)
    join_and_approve(bob, boh, admin, ah, beta, role="owner")
    return {"admin": (admin, ah), "alice": (alice, alh), "bob": (bob, boh), "carol": (carol, cah),
            "alpha": alpha, "beta": beta, "a_key": a_key, "b_key": b_key}


def test_visibility_member_sees_only_their_project_admin_sees_all(team):
    admin, _ = team["admin"]
    alice, _ = team["alice"]
    carol, _ = team["carol"]
    alpha, beta = team["alpha"], team["beta"]

    listed = alice.get("/api/projects").json()
    assert [p["id"] for p in listed["projects"]] == [alpha] and listed["current_id"] == alpha
    assert listed["projects"][0]["role"] == "member" and listed["projects"][0]["can_edit"] is False
    assert sorted(p["id"] for p in admin.get("/api/projects").json()["projects"]) == sorted([alpha, beta])
    assert carol.get("/api/projects").json() == {"projects": [], "current_id": None}

    for path in (f"/api/projects/{alpha}/board", f"/api/projects/{alpha}/tickets?column=todo", f"/api/projects/{alpha}/map",
                 f"/api/projects/{alpha}/requirements",
                 f"/api/projects/{alpha}", f"/api/projects/{alpha}/ticket-form", f"/api/tickets/{team['a_key']}",
                 f"/api/tickets/{team['a_key']}/log", f"/api/projects/{alpha}/style", f"/api/projects/{alpha}/members"):
        assert alice.get(path).status_code == 200, path
        assert admin.get(path).status_code == 200, path
    for path in (f"/api/projects/{beta}/board", f"/api/projects/{beta}/tickets?column=todo", f"/api/projects/{beta}/map",
                 f"/api/projects/{beta}/requirements",
                 f"/api/projects/{beta}", f"/api/tickets/{team['b_key']}", f"/api/tickets/{team['b_key']}/log",
                 f"/api/projects/{beta}/style-page", f"/api/projects/{beta}/members"):
        r = alice.get(path)
        assert r.status_code == 404, path
    assert alice.get(f"/api/projects/{alpha}/board").json()["role"] == "member"
    assert admin.get(f"/api/projects/{alpha}/board").json()["role"] == "admin"
    # The directory lists every name, and nothing else.
    directory = carol.get("/api/projects/directory").json()["projects"]
    assert directory == [{"id": alpha, "name": "Alpha"}, {"id": beta, "name": "Beta"}]


def test_member_writes_become_proposals_or_are_refused_and_owner_writes_are_allowed(team):
    alice, alh = team["alice"]
    bob, boh = team["bob"]
    alpha, beta = team["alpha"], team["beta"]
    a_key, b_key = team["a_key"], team["b_key"]
    sample = json.dumps(sample_work_items()).encode()

    def writes(pid: int, key: str):
        return [
            ("put", f"/api/projects/{pid}", {"name": "Renamed"}),
            ("put", f"/api/projects/{pid}/parallel", {"parallel": 2}),
            ("put", f"/api/projects/{pid}/auto-approve", {"auto_approve": True}),
            ("post", f"/api/projects/{pid}/start", None),
            ("post", f"/api/projects/{pid}/stop", None),
            ("post", f"/api/projects/{pid}/documents", {"role": "knowledge", "title": "T", "body": "B"}),
            ("put", f"/api/projects/{pid}/style", {"style": "<p>x</p>"}),
            ("delete", f"/api/projects/{pid}/style", None),
            ("post", f"/api/projects/{pid}/tickets", {"summary": "New"}),
            ("put", f"/api/tickets/{key}", {"summary": "Edited"}),
            ("post", f"/api/tickets/{key}/move", {"direction": "down"}),
            ("post", f"/api/tickets/{key}/requeue", {"answer": "x"}),
            ("post", f"/api/tickets/{key}/stop", None),
            ("post", f"/api/projects/{pid}/requirements", {"kind": "functional", "text": "Be fast."}),
            ("delete", f"/api/projects/{pid}/requirements/FR-01", None),
            ("post", f"/api/projects/{pid}/drafts", {"ids": ["FR-01"]}),
            ("delete", f"/api/tickets/{key}?confirm=yes", None),
        ]

    def call(c, h, method, path, body):
        if method == "delete":
            return c.delete(path, headers=h)
        return getattr(c, method)(path, json=body, headers=h)

    # Ticket and requirement changes become proposals (or fail on their own rules); a blocked ticket's requeue is
    # any member's to do (A-1 is not blocked here, so it fails); the rest stay owner-only.
    proposable = {f"/api/projects/{alpha}/tickets", f"/api/tickets/{a_key}", f"/api/tickets/{a_key}/requeue",
                  f"/api/projects/{alpha}/requirements", f"/api/projects/{alpha}/requirements/FR-01",
                  f"/api/projects/{alpha}/drafts", f"/api/tickets/{a_key}?confirm=yes"}
    for method, path, body in writes(alpha, a_key):
        r = call(alice, alh, method, path, body)
        if path in proposable:
            assert r.status_code in (202, 400), (method, path, r.text)
        else:
            assert r.status_code == 403 and r.json()["error"] == OWNER_ONLY, (method, path, r.text)
    r = alice.post(f"/api/projects/{alpha}/import", files={"work_items": ("w.json", sample, "application/json")}, headers=alh)
    assert r.status_code == 202, r.text
    r = alice.post(f"/api/tickets/{a_key}/files", files=[("files", ("a.txt", b"hi", "text/plain"))], headers=alh)
    assert r.status_code == 403
    # Nothing changed.
    assert alice.get(f"/api/tickets/{a_key}").json()["ticket"]["summary"] == "Alpha one"
    assert alice.get(f"/api/projects/{alpha}/board").json()["total"] == 1
    assert alice.get(f"/api/projects/{alpha}").json()["project"]["name"] == "Alpha"

    # Bob owns Beta: the same writes are not refused for permission (some fail on their own rules).
    for method, path, body in writes(beta, b_key):
        r = call(bob, boh, method, path, body)
        assert r.status_code != 403, (method, path, r.text)
    assert bob.get(f"/api/projects/{beta}").json()["project"]["role"] == "owner"
    r = bob.post(f"/api/projects/{beta}/import", files={"work_items": ("w.json", sample, "application/json")}, headers=boh)
    assert r.status_code == 200, r.text
    # But Bob gets nothing on Alpha.
    assert bob.put(f"/api/projects/{alpha}", json={"name": "x"}, headers=boh).status_code == 404
    assert bob.put(f"/api/tickets/{a_key}", json={"summary": "x"}, headers=boh).status_code == 404


def test_anyone_creates_a_project_for_a_repository_they_can_push_to(team, app_env):
    from ticket_runner.services import repo_access

    app_env.routes.update(repo_routes("carol/shop"))
    carol, cah = team["carol"]
    bob, boh = team["bob"]
    # No repository, or a checkout on the server: the admin's call.
    r = carol.post("/api/projects", json={"name": "Mine"}, headers=cah)
    assert r.status_code == 400 and "write access" in r.json()["error"]
    r = carol.post("/api/projects", json={"name": "Mine", "github_repo": "carol/shop", "directory": "/srv"}, headers=cah)
    assert r.status_code == 403
    # A repository they cannot push to.
    app_env.permissions["carol"] = "read"
    r = carol.post("/api/projects", json={"name": "Mine", "github_repo": "carol/shop"}, headers=cah)
    assert r.status_code == 400 and "can only read carol/shop" in r.json()["error"]
    # Bob, already in Beta, may create a project too (it fails here only on his GitHub access).
    app_env.permissions["bob"] = "none"
    r = bob.post("/api/projects", json={"name": "His", "github_repo": "carol/shop"}, headers=boh)
    assert r.status_code == 400 and "bob has no access to carol/shop" in r.json()["error"]
    # Write access: created, and Carol owns it.
    app_env.permissions["carol"] = "write"
    repo_access.clear_cache()
    r = carol.post("/api/projects", json={"name": "Mine", "github_repo": "carol/shop", "key_prefix": "M"}, headers=cah)
    assert r.status_code == 201, r.text
    assert r.json()["project"]["role"] == "owner"
    mine = r.json()["project"]["id"]
    members = carol.get(f"/api/projects/{mine}/members").json()["members"]
    assert [(m["user"]["login"], m["role"], m["github_access"]) for m in members] == [("carol", "owner", "write")]
    # As an owner she cannot point it at a repository she cannot push to, nor set a server checkout.
    app_env.routes.update(repo_routes("acme/secret"))
    app_env.permissions["carol"] = "none"
    repo_access.clear_cache()
    r = carol.put(f"/api/projects/{mine}", json={"github_repo": "acme/secret"}, headers=cah)
    assert r.status_code == 400 and "has no access to acme/secret" in r.json()["error"]
    assert carol.put(f"/api/projects/{mine}", json={"directory": "/srv"}, headers=cah).status_code == 403
    assert carol.put(f"/api/projects/{mine}/cypress-directory", json={"cypress_directory": "/x"}, headers=cah).status_code == 403
    assert carol.put(f"/api/projects/{mine}", json={"name": "Renamed"}, headers=cah).status_code == 200


def test_join_requests_show_github_access(team, app_env):
    app_env.routes.update(repo_routes("acme/alpha"))
    admin, ah = team["admin"]
    carol, cah = team["carol"]
    assert admin.put(f"/api/projects/{team['alpha']}", json={"github_repo": "acme/alpha"}, headers=ah).status_code == 200
    app_env.permissions["carol"] = "read"
    assert carol.post(f"/api/projects/{team['alpha']}/join", json={}, headers=cah).status_code == 201
    [request] = admin.get("/api/admin/requests").json()["requests"]
    assert request["github_repo"] == "acme/alpha" and request["github_access"] == "read"


def test_only_the_admin_deletes_projects(team):
    bob, boh = team["bob"]
    assert bob.delete(f"/api/projects/{team['beta']}?confirm=yes", headers=boh).status_code == 403
    admin, ah = team["admin"]
    r = admin.post("/api/projects", json={"name": "Gamma", "key_prefix": "G"}, headers=ah)
    assert r.status_code == 201 and r.json()["project"]["role"] == "admin"
    gid = r.json()["project"]["id"]
    members = admin.get(f"/api/projects/{gid}/members").json()["members"]
    assert [(m["user"]["login"], m["role"]) for m in members] == [("u", "owner")]  # the creator owns it
    assert admin.delete(f"/api/projects/{gid}?confirm=yes", headers=ah).status_code == 200
    db = open_database()
    assert db.execute("SELECT COUNT(*) AS n FROM project_members WHERE project_id = :p", {"p": gid}).fetchone()["n"] == 0
    db.close()


def test_people_can_be_in_many_projects(team):
    carol, cah = team["carol"]
    alice, alh = team["alice"]
    admin, ah = team["admin"]
    alpha, beta = team["alpha"], team["beta"]
    r = carol.post(f"/api/projects/{alpha}/join", json={"note": "hi"}, headers=cah)
    assert r.status_code == 201 and r.json()["membership"]["status"] == "pending"
    assert carol.post(f"/api/projects/{beta}/join", json={}, headers=cah).status_code == 201  # a second request
    r = carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah)
    assert r.status_code == 400 and r.json()["error"].startswith("You already asked to join Alpha")
    # Alice is in Alpha and may join Beta too, but not Alpha again.
    r = alice.post(f"/api/projects/{alpha}/join", json={}, headers=alh)
    assert r.status_code == 400 and r.json()["error"] == "You are already in Alpha."
    beta_request = alice.post(f"/api/projects/{beta}/join", json={}, headers=alh).json()["membership"]["id"]
    assert admin.post(f"/api/admin/requests/{beta_request}/approve", json={}, headers=ah).status_code == 200
    assert sorted(p["name"] for p in alice.get("/api/projects").json()["projects"]) == ["Alpha", "Beta"]
    assert admin.post(f"/api/projects/{beta}/join", json={}, headers=ah).json()["error"] == \
        "The admin already sees every project."
    # Leaving one keeps the other.
    assert alice.post(f"/api/projects/{alpha}/leave", headers=alh).status_code == 200
    assert alice.get(f"/api/projects/{alpha}/board").status_code == 404
    assert [p["name"] for p in alice.get("/api/projects").json()["projects"]] == ["Beta"]
    assert alice.post(f"/api/projects/{alpha}/leave", headers=alh).status_code == 400


def test_owners_decide_requests_to_join_their_project(team):
    carol, cah = team["carol"]
    alice, alh = team["alice"]
    bob, boh = team["bob"]  # owner of Beta
    alpha, beta = team["alpha"], team["beta"]
    to_beta = carol.post(f"/api/projects/{beta}/join", json={"note": "Let me in"}, headers=cah).json()["membership"]["id"]
    to_alpha = carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).json()["membership"]["id"]
    # Bob sees and decides Beta's requests only; a plain member of a project decides nothing.
    [seen] = bob.get(f"/api/projects/{beta}/requests").json()["requests"]
    assert (seen["user"]["login"], seen["note"]) == ("carol", "Let me in")
    assert bob.get(f"/api/projects/{alpha}/requests").status_code == 404  # not his project
    assert alice.get(f"/api/projects/{alpha}/requests").status_code == 403
    r = bob.post(f"/api/projects/{beta}/requests/{to_alpha}/approve", json={}, headers=boh)
    assert r.status_code == 400 and r.json()["error"] == "That request is not pending."  # Alpha's, not Beta's
    assert alice.post(f"/api/projects/{alpha}/requests/{to_alpha}/approve", json={}, headers=alh).status_code == 403
    r = bob.post(f"/api/projects/{beta}/requests/{to_beta}/approve", json={}, headers=boh)
    assert r.status_code == 200 and r.json()["notice"] == "Approved the request."
    assert carol.get(f"/api/projects/{beta}/board").json()["role"] == "member"
    assert bob.get(f"/api/projects/{beta}/requests").json()["requests"] == []
    assert carol.get(f"/api/projects/{alpha}/board").status_code == 404  # still waiting there


def test_join_approve_and_reject(team):
    carol, cah = team["carol"]
    admin, ah = team["admin"]
    alice, alh = team["alice"]
    alpha, beta = team["alpha"], team["beta"]

    r = carol.post(f"/api/projects/{beta}/join", json={"note": "I can help."}, headers=cah)
    request_id = r.json()["membership"]["id"]
    state = carol.get("/api/session").json()
    assert [(m["project_name"], m["status"], m["note"]) for m in state["memberships"]] == [("Beta", "pending", "I can help.")]
    assert carol.get(f"/api/projects/{beta}/board").status_code == 404  # not before approval

    # The admin inbox is the admin's (owners decide their own project's requests elsewhere).
    assert alice.get("/api/admin/requests").status_code == 403
    assert alice.post(f"/api/admin/requests/{request_id}/approve", json={}, headers=alh).status_code == 403
    pending = admin.get("/api/admin/requests").json()["requests"]
    assert [(p["user"]["login"], p["project_name"], p["note"]) for p in pending] == [("carol", "Beta", "I can help.")]

    r = admin.post(f"/api/admin/requests/{request_id}/reject", json={"note": "Full."}, headers=ah)
    assert r.status_code == 200 and r.json()["notice"] == "Rejected the request."
    state = carol.get("/api/session").json()
    assert state["memberships"][0]["status"] == "rejected" and state["memberships"][0]["decision_note"] == "Full."
    assert carol.get(f"/api/projects/{beta}/board").status_code == 404
    assert admin.post(f"/api/admin/requests/{request_id}/approve", json={}, headers=ah).json()["error"] == \
        "That request is not pending."

    # Asking again, and this time approved.
    request_id = carol.post(f"/api/projects/{beta}/join", json={}, headers=cah).json()["membership"]["id"]
    assert admin.post(f"/api/admin/requests/{request_id}/approve", json={"note": "Welcome"}, headers=ah).status_code == 200
    assert carol.get(f"/api/projects/{beta}/board").json()["role"] == "member"
    assert admin.get("/api/admin/requests").json()["requests"] == []
    assert alpha not in [p["id"] for p in carol.get("/api/projects").json()["projects"]]


def test_promote_to_owner_and_remove(team):
    admin, ah = team["admin"]
    alice, alh = team["alice"]
    bob, boh = team["bob"]
    alpha = team["alpha"]
    alice_id = alice.get("/api/session").json()["user"]["id"]

    assert alice.put(f"/api/projects/{alpha}", json={"name": "A2"}, headers=alh).status_code == 403
    # Only the admin changes roles, not even an owner of another project.
    assert bob.put(f"/api/projects/{alpha}/members/{alice_id}", json={"role": "owner"}, headers=boh).status_code == 403
    r = admin.put(f"/api/projects/{alpha}/members/{alice_id}", json={"role": "boss"}, headers=ah)
    assert r.status_code == 400 and r.json()["error"] == "Role must be owner or member."
    r = admin.put(f"/api/projects/{alpha}/members/{alice_id}", json={"role": "owner"}, headers=ah)
    assert r.status_code == 200
    assert [(m["user"]["login"], m["role"]) for m in r.json()["members"]] == [("alice", "owner"), ("u", "owner")]
    assert alice.get("/api/session").json()["memberships"][0]["role"] == "owner"
    assert alice.put(f"/api/projects/{alpha}", json={"name": "A2"}, headers=alh).status_code == 200
    assert alice.get(f"/api/projects/{alpha}/board").json()["can_edit"] is True

    # Back to member, then removed.
    admin.put(f"/api/projects/{alpha}/members/{alice_id}", json={"role": "member"}, headers=ah)
    assert alice.put(f"/api/projects/{alpha}", json={"name": "A3"}, headers=alh).status_code == 403
    assert alice.delete(f"/api/projects/{alpha}/members/{alice_id}", headers=alh).status_code == 403
    assert admin.delete(f"/api/projects/{alpha}/members/{alice_id}", headers=ah).status_code == 200
    assert alice.get(f"/api/projects/{alpha}/board").status_code == 404


def test_attachments_follow_the_project(team, env):
    admin, ah = team["admin"]
    alice, alh = team["alice"]
    bob, boh = team["bob"]
    r = admin.post(f"/api/tickets/{team['a_key']}/files", files=[("files", ("a.txt", b"hi", "text/plain"))], headers=ah)
    assert r.status_code == 201, r.text
    file = r.json()["files"][0]
    assert alice.get(file["url"]).status_code == 200
    assert bob.get(file["url"]).status_code == 404
    assert alice.delete(f"/api/files/{file['id']}", headers=alh).status_code == 403
    assert bob.delete(f"/api/files/{file['id']}", headers=boh).status_code == 404
    assert admin.delete(f"/api/files/{file['id']}", headers=ah).status_code == 200
