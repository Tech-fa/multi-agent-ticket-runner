"""Public boards and view-only share links: exact fields, every visitor, and links that stop working."""

from __future__ import annotations

import logging

from ticket_runner.db import open_database
from ticket_runner.services.sharing import (
    PUBLIC_BOARD_FIELDS,
    PUBLIC_COLUMN_FIELDS,
    PUBLIC_PROJECT_FIELDS,
    PUBLIC_TICKET_FIELDS,
    SHARE_BOARD_FIELDS,
    SHARE_COLUMN_FIELDS,
    SHARE_CRITERION_FIELDS,
    SHARE_SCOPE_FIELDS,
    SHARE_TICKET_CARD_FIELDS,
    SHARE_TICKET_FIELDS,
)

from _api_fixtures import (  # noqa: F401
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)

UNAVAILABLE = {"error": "This board is not available."}

TICKET = {
    "summary": "Show the board",
    "description": "A visitor can read this.",
    "priority": "must",
    "goal": "The board is readable.",
    "scope_in": "Board\nTicket",
    "scope_out": "Settings",
    "depends_on": [],
    "criteria": [{"id": "AC-1", "criterion": "The title is shown.", "verification": "look", "threshold": "once", "covers": ""}],
}


def _keys(body: dict, allowed: tuple[str, ...]) -> None:
    assert set(body) == set(allowed), body


def _assert_public_board(body: dict) -> None:
    _keys(body, PUBLIC_BOARD_FIELDS)
    assert isinstance(body["columns"], list) and body["columns"]
    for col in body["columns"]:
        _keys(col, PUBLIC_COLUMN_FIELDS)
        assert col["count"] == len(col["tickets"])
        for ticket in col["tickets"]:
            _keys(ticket, PUBLIC_TICKET_FIELDS)


def _assert_share_board(body: dict) -> None:
    _keys(body, SHARE_BOARD_FIELDS)
    for col in body["columns"]:
        _keys(col, SHARE_COLUMN_FIELDS)
        for ticket in col["tickets"]:
            _keys(ticket, SHARE_TICKET_CARD_FIELDS)


def _assert_share_ticket(body: dict) -> None:
    _keys(body, SHARE_TICKET_FIELDS)
    _keys(body["scope"], SHARE_SCOPE_FIELDS)
    for ac in body["acceptance_criteria"]:
        _keys(ac, SHARE_CRITERION_FIELDS)


def _setup(client, monkeypatch):
    admin = client
    ah = sign_in(admin)
    private_id = make_project(admin, ah, name="Private", key_prefix="P")
    public_id = make_project(admin, ah, name="Public", key_prefix="U")
    admin.post(f"/api/projects/{private_id}/epics", json={"id": "E01", "name": "Core"}, headers=ah)
    admin.post(f"/api/projects/{public_id}/epics", json={"id": "E01", "name": "Core"}, headers=ah)
    p_key = admin.post(f"/api/projects/{private_id}/tickets", json={**TICKET, "epic": "E01"}, headers=ah).json()["key"]
    u_key = admin.post(f"/api/projects/{public_id}/tickets", json={**TICKET, "epic": "E01"}, headers=ah).json()["key"]
    owner = new_client(admin)
    member = new_client(admin)
    outsider = new_client(admin)
    oh = login_as(owner, monkeypatch, "olive", 21)
    mh = login_as(member, monkeypatch, "mira", 22)
    xh = login_as(outsider, monkeypatch, "xan", 23)
    join_and_approve(owner, oh, admin, ah, public_id, role="owner")
    join_and_approve(member, mh, admin, ah, public_id)
    join_and_approve(owner, oh, admin, ah, private_id, role="owner")
    join_and_approve(member, mh, admin, ah, private_id)
    assert admin.put(f"/api/projects/{public_id}/public-board", json={"enabled": True}, headers=ah).status_code == 200
    share = admin.post(f"/api/projects/{private_id}/share-link", headers=ah).json()["share_url"]
    code = share.rsplit("/", 1)[-1]
    assert len(code) >= 22
    return {
        "admin": (admin, ah), "owner": (owner, oh), "member": (member, mh), "outsider": (outsider, xh),
        "anon": new_client(admin),
        "private": private_id, "public": public_id, "p_key": p_key, "u_key": u_key, "code": code,
    }


def test_public_project_list_shows_only_public_boards(client, monkeypatch):
    team = _setup(client, monkeypatch)
    listed = team["anon"].get("/api/public/projects")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert set(body) == {"projects"}
    assert [p["id"] for p in body["projects"]] == [team["public"]]
    for project in body["projects"]:
        assert set(project) == set(PUBLIC_PROJECT_FIELDS), project
        assert project["name"] == "Public"
        assert isinstance(project["hue"], int) and 0 <= project["hue"] <= 7
        assert project["initials"] != ""
    dumped = listed.text
    for leak in ("Private", "olive", "mira", "github_repo", "share_code", team["code"]):
        assert leak not in dumped
    assert listed.headers["x-robots-tag"] == "noindex"

    outsider, _ = team["outsider"]
    signed = outsider.get("/api/public/projects")
    assert signed.status_code == 200
    assert [p["id"] for p in signed.json()["projects"]] == [team["public"]]
    mine = outsider.get("/api/projects").json()["projects"]
    assert mine == []

    admin, ah = team["admin"]
    assert admin.put(f"/api/projects/{team['public']}/public-board", json={"enabled": False}, headers=ah).status_code == 200
    gone = team["anon"].get("/api/public/projects")
    assert gone.status_code == 200 and gone.json() == {"projects": []}


def test_public_answers_have_only_the_allowed_fields(client, monkeypatch):
    team = _setup(client, monkeypatch)
    anon = team["anon"]
    public = anon.get(f"/api/public/projects/{team['public']}/board")
    assert public.status_code == 200, public.text
    _assert_public_board(public.json())
    assert public.json()["name"] == "Public"
    titles = [t["title"] for col in public.json()["columns"] for t in col["tickets"]]
    assert "Show the board" in titles
    dumped = public.text
    for leak in ("olive", "mira", "xan", "avatar", "github_repo", "help_note", "pr_urls", team["u_key"] + "x"):
        assert leak not in dumped
    assert public.headers["x-robots-tag"] == "noindex"

    share = anon.get(f"/api/share/{team['code']}")
    assert share.status_code == 200, share.text
    _assert_share_board(share.json())
    assert share.json()["name"] == "Private"
    assert share.headers["referrer-policy"] == "no-referrer"
    assert share.headers["x-robots-tag"] == "noindex"
    assert str(team["private"]) not in share.json()["name"]

    ticket = anon.get(f"/api/share/{team['code']}/tickets/{team['p_key']}")
    assert ticket.status_code == 200, ticket.text
    body = ticket.json()
    _assert_share_ticket(body)
    assert body["title"] == "Show the board" and body["details"] == "A visitor can read this."
    assert body["goal"] == "The board is readable." and body["epic"] == "Core"
    assert body["scope"]["in"] == ["Board", "Ticket"]
    assert "help_note" not in ticket.text and "olive" not in ticket.text


def test_each_visitor_on_private_public_share_replaced_and_off(client, monkeypatch):
    team = _setup(client, monkeypatch)
    admin, ah = team["admin"]
    visitors = {
        "signed out": team["anon"],
        "not a member": team["outsider"][0],
        "member": team["member"][0],
        "owner": team["owner"][0],
    }
    private, public, code = team["private"], team["public"], team["code"]
    p_key = team["p_key"]

    for name, visitor in visitors.items():
        r = visitor.get(f"/api/public/projects/{private}/board")
        assert r.status_code == 404 and r.json() == UNAVAILABLE, name
        r = visitor.get("/api/public/projects/99999/board")
        assert r.status_code == 404 and r.json() == UNAVAILABLE, name
        r = visitor.get(f"/api/public/projects/{public}/board")
        assert r.status_code == 200, name
        _assert_public_board(r.json())

        r = visitor.get(f"/api/share/{code}")
        if name == "signed out":
            assert r.status_code == 200, r.text
            _assert_share_board(r.json())
            t = visitor.get(f"/api/share/{code}/tickets/{p_key}")
            assert t.status_code == 200
            _assert_share_ticket(t.json())
        else:
            assert r.status_code == 200 and r.json() == {"redirect": f"/projects/{private}/board"}, name
            t = visitor.get(f"/api/share/{code}/tickets/{p_key}")
            assert t.status_code == 200 and t.json()["redirect"].startswith(f"/projects/{private}/board"), name

        for bad in ("not-a-real-share-code-value", "short"):
            miss = visitor.get(f"/api/share/{bad}")
            assert miss.status_code == 404 and miss.json() == UNAVAILABLE, (name, bad)

    replaced = admin.post(f"/api/projects/{private}/share-link/replace", headers=ah).json()["share_url"].rsplit("/", 1)[-1]
    assert replaced != code
    for name, visitor in visitors.items():
        old = visitor.get(f"/api/share/{code}")
        assert old.status_code == 404 and old.json() == UNAVAILABLE, name
        now = visitor.get(f"/api/share/{replaced}")
        if name == "signed out":
            assert now.status_code == 200, name
        else:
            assert now.json() == {"redirect": f"/projects/{private}/board"}, name

    assert admin.delete(f"/api/projects/{private}/share-link", headers=ah).status_code == 200
    for name, visitor in visitors.items():
        gone = visitor.get(f"/api/share/{replaced}")
        assert gone.status_code == 404 and gone.json() == UNAVAILABLE, name
        ticket = visitor.get(f"/api/share/{replaced}/tickets/{p_key}")
        assert ticket.status_code == 404 and ticket.json() == UNAVAILABLE, name

    assert admin.put(f"/api/projects/{public}/public-board", json={"enabled": False}, headers=ah).status_code == 200
    for name, visitor in visitors.items():
        off = visitor.get(f"/api/public/projects/{public}/board")
        assert off.status_code == 404 and off.json() == UNAVAILABLE, name


def test_existing_board_still_needs_sign_in_and_public_reads_do_not_reconcile_or_switch_project(client, monkeypatch):
    team = _setup(client, monkeypatch)
    anon = team["anon"]
    assert anon.get(f"/api/projects/{team['public']}/board").status_code == 401
    member, mh = team["member"]
    assert member.get(f"/api/projects/{team['public']}/board").status_code == 200
    before = member.get("/api/projects").json()["current_id"]

    db = open_database()
    db.execute("UPDATE projects SET runner_on = 2 WHERE id = :id", {"id": team["public"]})
    db.close()
    assert anon.get(f"/api/public/projects/{team['public']}/board").status_code == 200
    db = open_database()
    row = db.execute("SELECT runner_on FROM projects WHERE id = :id", {"id": team["public"]}).fetchone()
    db.close()
    assert int(row["runner_on"]) == 2

    member.get(f"/api/public/projects/{team['public']}/board")
    member.get(f"/api/share/{team['code']}")
    assert member.get("/api/projects").json()["current_id"] == before


def test_blocked_ticket_hides_its_note_on_a_share_link(client, monkeypatch):
    team = _setup(client, monkeypatch)
    db = open_database()
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Secret blocker note' WHERE ticket_key = :k",
               {"k": team["p_key"]})
    db.close()
    body = team["anon"].get(f"/api/share/{team['code']}/tickets/{team['p_key']}").json()
    _assert_share_ticket(body)
    assert body["status"] == "Needs human"
    assert "Secret blocker note" not in str(body)
    board = team["anon"].get(f"/api/share/{team['code']}").text
    assert "Secret blocker note" not in board


def test_a_visitor_can_request_to_join_and_the_owner_sees_it(client, monkeypatch):
    team = _setup(client, monkeypatch)
    outsider, xh = team["outsider"]
    r = outsider.post(f"/api/projects/{team['public']}/join", json={"note": "I can help."}, headers=xh)
    assert r.status_code == 201, r.text
    owner, _ = team["owner"]
    requests = owner.get(f"/api/projects/{team['public']}/requests").json()["requests"]
    assert any(req["user"]["login"] == "xan" and req["note"] == "I can help." for req in requests)


def test_only_owners_change_sharing_and_members_cannot_read_the_code(client, monkeypatch):
    team = _setup(client, monkeypatch)
    member, mh = team["member"]
    public = team["public"]
    assert member.put(f"/api/projects/{public}/public-board", json={"enabled": False}, headers=mh).status_code == 403
    assert member.get(f"/api/projects/{public}/sharing").status_code == 403
    owner, oh = team["owner"]
    view = owner.get(f"/api/projects/{team['private']}/sharing").json()
    assert set(view) == {"public_board", "public_url", "share_url"}
    assert view["share_url"].endswith(team["code"])
    assert team["anon"].get(f"/api/projects/{public}/sharing").status_code == 401


def test_public_reads_are_rate_limited_per_address(client, monkeypatch):
    team = _setup(client, monkeypatch)
    anon = team["anon"]
    path = f"/api/public/projects/{team['public']}/board"
    codes = [anon.get(path).status_code for _ in range(60)]
    assert codes == [200] * 60
    assert anon.get(path).status_code == 429


def test_unavailable_html_is_the_same_404_page(client, env, monkeypatch):
    team = _setup(client, monkeypatch)
    dist = env / "root" / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    from fastapi.testclient import TestClient
    from ticket_runner.api.app import create_app

    anon = TestClient(create_app())
    private = anon.get(f"/projects/{team['private']}/board")
    missing = anon.get("/projects/99999/board")
    bad = anon.get("/share/not-a-real-share-code-value")
    assert private.status_code == missing.status_code == bad.status_code == 404
    assert private.text == missing.text == bad.text
    public = anon.get(f"/projects/{team['public']}/board")
    share = anon.get(f"/share/{team['code']}")
    assert public.status_code == 200 and share.status_code == 200
    assert public.headers["x-robots-tag"] == "noindex"
    assert share.headers["referrer-policy"] == "no-referrer"
    member, _ = team["member"]
    outsider, _ = team["outsider"]
    signed_member = TestClient(create_app())
    signed_member.cookies.update(member.cookies)
    signed_outsider = TestClient(create_app())
    signed_outsider.cookies.update(outsider.cookies)
    assert signed_member.get(f"/projects/{team['private']}/board").status_code == 200
    assert signed_outsider.get(f"/projects/{team['private']}/board").status_code == 200


def test_share_codes_are_redacted_from_log_records():
    from ticket_runner.api.app import _RedactShareCodes

    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1", "GET", "/api/share/SuperSecretShareCodeValue12", "1.1", 200), None)
    assert _RedactShareCodes().filter(record) is True
    assert "SuperSecretShareCodeValue12" not in str(record.args)
    assert "/api/share/[redacted]" in str(record.args)
