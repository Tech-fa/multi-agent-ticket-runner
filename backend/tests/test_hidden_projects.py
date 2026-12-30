"""Hidden projects and invitations (RUN-142): who can tell a project exists, and who can get in."""

from __future__ import annotations

import threading

import httpx
import pytest

from ticket_runner.db import fetch_one, open_database
from ticket_runner.services import email as mail
from ticket_runner.services import users

from _api_fixtures import (  # noqa: F401 (fixtures)
    client,
    env,
    github_login,
    identity,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)

MISSING = 999_999
ACCOUNTS = {"alice": 11, "bob": 12, "carol": 13, "dave": 14, "boss": 1}


@pytest.fixture
def github(monkeypatch):
    """GitHub's answer to "who has this username now": {login: id}, changed by a test that renames someone."""
    accounts = dict(ACCOUNTS)

    def account(login: str, transport=None):
        gid = accounts.get(login.lower())
        return None if gid is None else {"id": gid, "login": login.lower(), "avatar_url": ""}

    monkeypatch.setattr(users, "github_account", account)
    return accounts


@pytest.fixture
def team(client, github, monkeypatch):  # noqa: F811
    """Alpha: the admin made it, Bob owns it, Alice is a member. Carol is signed in and outside."""
    ah = sign_in(client)
    alpha = make_project(client, ah, name="Alpha", key_prefix="A")
    key = client.post(f"/api/projects/{alpha}/tickets", json={"summary": "Secret plan"}, headers=ah).json()["key"]
    people = {"admin": (client, ah)}
    for login in ("alice", "bob", "carol"):
        c = new_client(client)
        people[login] = (c, login_as(c, monkeypatch, login, ACCOUNTS[login]))
    join_and_approve(*people["alice"], client, ah, alpha)
    join_and_approve(*people["bob"], client, ah, alpha, role="owner")
    return {**people, "alpha": alpha, "key": key}


def _hide(team, on: bool = True) -> dict:
    bob, boh = team["bob"]
    r = bob.put(f"/api/projects/{team['alpha']}", json={"hidden": on}, headers=boh)
    assert r.status_code == 200, r.text
    return r.json()["project"]


def _invite(team, login: str, by: str = "bob"):
    c, h = team[by]
    return c.post(f"/api/projects/{team['alpha']}/invitations", json={"login": login}, headers=h)


def _token(c, h) -> dict:
    r = c.post("/api/tokens", json={"machine": "laptop"}, headers=h)
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def _names(c) -> list[str]:
    return [p["name"] for p in c.get("/api/projects/directory").json()["projects"]]


def _mine(c) -> list[dict]:
    return c.get("/api/invitations").json()["invitations"]


# --- AC-1 ---------------------------------------------------------------------------------------------------

def test_a_project_is_not_hidden_by_default_and_joining_works(team):
    carol, cah = team["carol"]
    alpha = team["alpha"]
    assert team["bob"][0].get(f"/api/projects/{alpha}").json()["project"]["hidden"] is False
    assert _names(carol) == ["Alpha"]
    assert carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).status_code == 201


def test_a_project_from_before_the_column_is_not_hidden(pg_database):
    from ticket_runner.db import forget_migrations
    from ticket_runner.services.projects import create_project, project_by_id, project_hidden

    db = open_database(pg_database)
    pid = int(create_project(db, "Old", "", "main", "", "O")["id"])
    db.execute("ALTER TABLE projects DROP COLUMN hidden")
    db.execute("DROP TABLE project_invitations")
    db.close()
    forget_migrations()
    db = open_database(pg_database)
    assert project_hidden(project_by_id(db, pid)) is False
    assert db.execute("SELECT COUNT(*) AS n FROM project_invitations").fetchone()["n"] == 0
    db.close()


# --- AC-2 ---------------------------------------------------------------------------------------------------

def _answers(c, headers: dict, paths: dict, project_id: int) -> dict:
    out = {}
    for path, operations in paths.items():
        if "{project_id}" not in path:
            continue
        url = path.replace("{project_id}", str(project_id))
        for name in ("user_id", "request_id", "invitation_id", "doc_id", "draft_id", "id"):
            url = url.replace("{" + name + "}", "1")
        url = url.replace("{path}", "AGENTS.md").replace("{req_id}", "FR-01")
        for method in operations:
            body = {} if method == "get" else {"headers": headers}
            if method in ("post", "put", "patch"):
                body["json"] = {"login": "dave", "enabled": True, "note": "x"}
            if method == "get" and "Authorization" in headers:
                body["headers"] = headers
            r = c.request(method.upper(), url, **body)
            out[method + " " + path] = (r.status_code, r.text, r.headers.get("content-type"))
    return out


@pytest.mark.parametrize("who", ["cookie", "token"])
def test_to_an_outsider_every_address_of_a_hidden_project_is_a_missing_project(team, who):
    _hide(team)
    carol, cah = team["carol"]
    paths = carol.get("/api/openapi.json").json()["paths"]
    headers = cah
    if who == "token":
        headers = _token(carol, cah)
        carol = new_client(carol)
    hidden, missing = (_answers(carol, headers, paths, pid) for pid in (team["alpha"], MISSING))
    assert len(hidden) > 40
    assert {k: v for k, v in hidden.items() if v != missing[k]} == {}
    assert hidden["post /api/projects/{project_id}/join"][:2] == (404, '{"error":"That project does not exist."}')
    assert hidden["post /api/projects/{project_id}/leave"][0] == 404


def test_a_hidden_project_is_left_out_of_every_list(team):
    _hide(team)
    carol, cah = team["carol"]
    assert _names(carol) == []
    assert _names(team["alice"][0]) == ["Alpha"] and _names(team["admin"][0]) == ["Alpha"]
    assert carol.get("/api/projects").json()["projects"] == []
    assert carol.get("/api/public/projects").json()["projects"] == []
    for method, path in (("GET", ""), ("GET", "/history"), ("GET", "/log"), ("PUT", ""), ("DELETE", "?confirm=yes")):
        answers = [carol.request(method, f"/api/tickets/{key}{path}", headers=cah, **({"json": {}} if method == "PUT" else {}))
                   for key in (team["key"], "A-9999")]
        assert (answers[0].status_code, answers[0].text) == (answers[1].status_code, answers[1].text), (method, path)
        assert answers[0].status_code == 404


def test_requests_that_were_waiting_stay_and_a_refused_one_is_forgotten(team):
    carol, cah = team["carol"]
    bob, boh = team["bob"]
    alpha = team["alpha"]
    request_id = carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).json()["membership"]["id"]
    _hide(team)
    assert [r["id"] for r in bob.get(f"/api/projects/{alpha}/requests").json()["requests"]] == [request_id]
    assert _names(carol) == []
    assert carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).status_code == 404
    assert bob.post(f"/api/projects/{alpha}/requests/{request_id}/reject", json={}, headers=boh).status_code == 200
    assert carol.get("/api/session").json()["memberships"] == []


def test_a_waiting_request_can_be_cancelled_or_approved_after_hiding(team):
    carol, cah = team["carol"]
    bob, boh = team["bob"]
    alpha = team["alpha"]
    request_id = carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).json()["membership"]["id"]
    _hide(team)
    assert carol.post(f"/api/projects/{alpha}/leave", headers=cah).status_code == 200
    assert carol.post(f"/api/projects/{alpha}/leave", headers=cah).status_code == 404
    _hide(team, False)
    request_id = carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).json()["membership"]["id"]
    _hide(team)
    assert bob.post(f"/api/projects/{alpha}/requests/{request_id}/approve", json={}, headers=boh).status_code == 200
    assert carol.get(f"/api/projects/{alpha}/board").status_code == 200


# --- AC-3, and the share link ---------------------------------------------------------------------------------

def test_hiding_turns_the_public_board_off_and_keeps_it_off(team):
    bob, boh = team["bob"]
    alpha = team["alpha"]
    board = f"/api/projects/{alpha}/public-board"
    assert bob.put(board, json={"enabled": True}, headers=boh).json()["public_board"] is True
    assert _hide(team)["hidden"] is True
    assert bob.get(f"/api/projects/{alpha}/sharing").json()["public_board"] is False
    r = bob.put(board, json={"enabled": True}, headers=boh)
    assert r.status_code == 400 and "hidden project cannot have a public board" in r.json()["error"]
    assert new_client(bob).get(f"/api/public/projects/{alpha}/board").status_code == 404
    assert bob.put(board, json={"enabled": False}, headers=boh).status_code == 200
    # Showing it again does not bring the public board back, and another setting leaves hidden alone.
    assert bob.put(f"/api/projects/{alpha}", json={"name": "Alpha"}, headers=boh).json()["project"]["hidden"] is True
    assert _hide(team, False)["hidden"] is False
    assert bob.get(f"/api/projects/{alpha}/sharing").json()["public_board"] is False
    assert bob.put(board, json={"enabled": True}, headers=boh).json()["public_board"] is True


def test_a_share_link_keeps_working_for_everyone(team):
    bob, boh = team["bob"]
    url = bob.post(f"/api/projects/{team['alpha']}/share-link", headers=boh).json()["share_url"]
    code = url.rsplit("/", 1)[-1]
    _hide(team)
    ticket = f"/api/share/{code}/tickets/{team['key']}"
    for c in (new_client(bob), team["carol"][0]):  # signed out, and signed in but outside: no page to send them to
        assert c.get(f"/api/share/{code}").json()["name"] == "Alpha"
        assert c.get(ticket).json()["title"] == "Secret plan"
    assert "redirect" in team["alice"][0].get(f"/api/share/{code}").json()
    assert "redirect" in team["alice"][0].get(ticket).json()


# --- AC-4 ---------------------------------------------------------------------------------------------------

def test_only_owners_and_the_admin_hide_invite_and_cancel_and_never_a_token(team):
    alpha = team["alpha"]
    invitation = _invite(team, "carol").json()["invitation"]["id"]
    calls = (("PUT", f"/api/projects/{alpha}", {"hidden": True}),
             ("POST", f"/api/projects/{alpha}/invitations", {"login": "dave"}),
             ("DELETE", f"/api/projects/{alpha}/invitations/{invitation}", None))

    def statuses(c, h):
        return [c.request(m, p, headers=h, **({"json": b} if b else {})).status_code for m, p, b in calls]

    assert statuses(*team["alice"]) == [403, 403, 403]
    assert team["alice"][0].get(f"/api/projects/{alpha}/invitations").status_code == 403
    assert statuses(*team["carol"]) == [404, 404, 404]
    for who in ("bob", "admin"):
        assert statuses(new_client(team["bob"][0]), _token(*team[who])) == [403, 403, 403]
    assert team["bob"][0].get(f"/api/projects/{alpha}").json()["project"]["hidden"] is False
    assert len(team["bob"][0].get(f"/api/projects/{alpha}/invitations").json()["invitations"]) == 1
    assert statuses(*team["admin"]) == [200, 201, 200]


def test_a_token_cannot_accept_or_decline(team):
    _invite(team, "carol")
    carol, cah = team["carol"]
    [invitation] = _mine(carol)
    token = _token(carol, cah)
    for answer in ("accept", "decline"):
        assert new_client(carol).post(f"/api/invitations/{invitation['id']}/{answer}", headers=token).status_code == 403
    assert len(_mine(carol)) == 1


# --- AC-5 ---------------------------------------------------------------------------------------------------

def test_an_invitation_is_for_one_account_and_works_once(team, monkeypatch):
    _hide(team)
    alpha = team["alpha"]
    carol, cah = team["carol"]
    invitation = _invite(team, "@Carol").json()["invitation"]
    accept = f"/api/invitations/{invitation['id']}/accept"
    dave = new_client(carol)
    dah = login_as(dave, monkeypatch, "dave", ACCOUNTS["dave"])
    assert _mine(dave) == [] and dave.post(accept, headers=dah).status_code == 404
    assert team["admin"][0].post(accept, headers=team["admin"][1]).status_code == 400
    assert carol.get(f"/api/projects/{alpha}/board").status_code == 404  # not before accepting
    r = carol.post(accept, headers=cah)
    assert r.status_code == 200 and r.json() == {"project_id": alpha, "notice": "You joined Alpha."}
    assert carol.get(f"/api/projects/{alpha}/board").json()["role"] == "member"
    assert carol.post(accept, headers=cah).status_code == 404 and _mine(carol) == []


def test_cancelled_and_declined_invitations_give_nothing(team):
    alpha = team["alpha"]
    carol, cah = team["carol"]
    bob, boh = team["bob"]
    first = _invite(team, "carol").json()["invitation"]["id"]
    assert bob.delete(f"/api/projects/{alpha}/invitations/{first}", headers=boh).status_code == 200
    assert bob.delete(f"/api/projects/{alpha}/invitations/{first}", headers=boh).status_code == 404
    second = _invite(team, "carol").json()["invitation"]["id"]
    assert carol.post(f"/api/invitations/{second}/decline", headers=cah).status_code == 200
    for dead in (first, second):
        assert carol.post(f"/api/invitations/{dead}/accept", headers=cah).status_code == 404
    assert carol.get(f"/api/projects/{alpha}/board").status_code == 404
    assert bob.get(f"/api/projects/{alpha}/invitations").json()["invitations"] == []


def test_an_owner_cannot_cancel_another_projects_invitation(team):
    admin, ah = team["admin"]
    bob, boh = team["bob"]
    beta = make_project(admin, ah, name="Beta", key_prefix="B")
    other = admin.post(f"/api/projects/{beta}/invitations", json={"login": "carol"}, headers=ah).json()["invitation"]["id"]
    assert bob.delete(f"/api/projects/{team['alpha']}/invitations/{other}", headers=boh).status_code == 404
    assert len(_mine(team["carol"][0])) == 1


def test_a_reused_username_does_not_get_in_and_a_renamed_account_does(team, github, monkeypatch):
    """dave (14) is invited before signing in, renames to david, and someone else takes "dave"."""
    invited = _invite(team, "dave").json()["invitation"]["id"]
    taker, david = new_client(team["bob"][0]), new_client(team["bob"][0])
    tah = login_as(taker, monkeypatch, "dave", 9014)
    assert _mine(taker) == [] and taker.post(f"/api/invitations/{invited}/accept", headers=tah).status_code == 404
    dah = login_as(david, monkeypatch, "david", ACCOUNTS["dave"])
    assert [i["id"] for i in _mine(david)] == [invited]  # there at the first sign-in
    assert david.post(f"/api/invitations/{invited}/accept", headers=dah).status_code == 200
    assert taker.get(f"/api/projects/{team['alpha']}/board").status_code == 404


def test_two_accepts_at_once_use_it_once(team):
    from ticket_runner.services.invitations import InvitationNotFound, answer_invitation

    invited = _invite(team, "carol").json()["invitation"]["id"]
    results: list[str] = []

    def go():
        db = open_database()
        try:
            answer_invitation(db, fetch_one(db, "SELECT * FROM users WHERE login = 'carol'"), invited, True)
            results.append("in")
        except InvitationNotFound:
            results.append("no")
        finally:
            db.close()

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["in", "no", "no", "no"]


# --- AC-6 ---------------------------------------------------------------------------------------------------

def test_an_open_invitation_shows_a_name_and_a_sender_only(team):
    _hide(team)
    carol, cah = team["carol"]
    invited = _invite(team, "carol").json()["invitation"]["id"]
    assert carol.get("/api/invitations").json() == {
        "invitations": [{"id": invited, "project_name": "Alpha", "invited_by": "bob"}]}
    assert carol.get("/api/session").json()["memberships"] == []
    assert carol.get("/api/projects").json()["projects"] == []
    paths = carol.get("/api/openapi.json").json()["paths"]
    assert _answers(carol, cah, paths, team["alpha"]) == _answers(carol, cah, paths, MISSING)
    token = _token(carol, cah)
    for body in ({"project_id": team["alpha"]}, {}):
        r = new_client(carol).post("/api/jobs/next", json={"machine": "m", "agent": "claude", **body}, headers=token)
        assert r.status_code == 403, r.text


# --- AC-7 ---------------------------------------------------------------------------------------------------

def test_members_keep_access_and_people_who_left_need_a_new_invitation(team):
    _hide(team)
    alice, alh = team["alice"]
    admin, ah = team["admin"]
    carol, cah = team["carol"]
    alpha = team["alpha"]
    r = alice.post(f"/api/projects/{alpha}/tickets", json={"summary": "My idea"}, headers=alh)
    proposal = r.json()["proposal"]["id"]
    assert alice.get(f"/api/projects/{alpha}/board").status_code == 200
    db = open_database()
    alice_id = fetch_one(db, "SELECT id FROM users WHERE login = 'alice'")["id"]
    db.execute("""INSERT INTO job_runs (id, user_id, project_id, kind, ticket_key, started_at, ended_at)
                  VALUES ('r1', :u, :p, 'implement', :k, to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS'), 'x')""",
               {"u": alice_id, "p": alpha, "k": team["key"]})
    db.close()
    assert "Alpha" in alice.get("/api/usage?group=project").text

    assert alice.post(f"/api/projects/{alpha}/leave", headers=alh).status_code == 200
    assert _names(alice) == [] and alice.get(f"/api/projects/{alpha}/board").status_code == 404
    assert alice.post(f"/api/projects/{alpha}/join", json={}, headers=alh).status_code == 404
    # Nor through what they did there before.
    assert alice.get("/api/me/proposals").json()["proposals"] == []
    assert alice.get(f"/api/proposals/{proposal}").status_code == 404
    for group in ("project", "ticket"):
        text = alice.get(f"/api/usage?group={group}").text
        assert "Alpha" not in text and team["key"] not in text and "Secret plan" not in text

    again = _invite(team, "alice").json()["invitation"]["id"]
    assert alice.post(f"/api/invitations/{again}/accept", headers=alh).status_code == 200
    assert len(alice.get("/api/me/proposals").json()["proposals"]) == 1

    # Removed: the same, and the invitation that let them in is used up.
    joined = _invite(team, "carol").json()["invitation"]["id"]
    assert carol.post(f"/api/invitations/{joined}/accept", headers=cah).status_code == 200
    carol_id = carol.get("/api/session").json()["user"]["id"]
    assert admin.delete(f"/api/projects/{alpha}/members/{carol_id}", headers=ah).status_code == 200
    assert carol.get(f"/api/projects/{alpha}/board").status_code == 404 and _names(carol) == []
    assert carol.post(f"/api/invitations/{joined}/accept", headers=cah).status_code == 404


def test_a_request_approved_while_invited_uses_up_the_invitation(team):
    """Otherwise the leftover invitation would let the person back in after they are removed."""
    carol, cah = team["carol"]
    admin, ah = team["admin"]
    bob, boh = team["bob"]
    alpha = team["alpha"]
    invited = _invite(team, "carol").json()["invitation"]["id"]
    asked = carol.post(f"/api/projects/{alpha}/join", json={}, headers=cah).json()["membership"]["id"]
    assert bob.post(f"/api/projects/{alpha}/requests/{asked}/approve", json={}, headers=boh).status_code == 200
    assert _mine(carol) == []
    carol_id = carol.get("/api/session").json()["user"]["id"]
    admin.delete(f"/api/projects/{alpha}/members/{carol_id}", headers=ah)
    assert carol.post(f"/api/invitations/{invited}/accept", headers=cah).status_code == 404


# --- sending one ---------------------------------------------------------------------------------------------

def test_who_cannot_be_invited(team):
    carol, cah = team["carol"]
    for login, words in (("", "Enter a GitHub username"), ("a/b", "Enter a GitHub username"),
                         ("nobody", "no GitHub user named nobody"), ("alice", "already in this project"),
                         ("boss", "already sees every project")):
        r = _invite(team, login)
        assert r.status_code == 400 and words in r.json()["error"], (login, r.text)
    assert _invite(team, "dave").status_code == 201
    assert "already invited" in _invite(team, "dave").json()["error"]
    assert carol.post(f"/api/projects/{team['alpha']}/join", json={}, headers=cah).status_code == 201
    assert "already asked to join" in _invite(team, "carol").json()["error"]


def test_the_owner_is_told_when_the_allowlist_keeps_the_person_out(team, monkeypatch):
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "alice,bob,carol")
    r = _invite(team, "dave").json()
    assert "allowlist" in r["notice"] and "admin" in r["notice"] and r["invitation"]["may_sign_in"] is False
    r = _invite(team, "carol").json()
    assert "allowlist" not in r["notice"] and r["invitation"]["may_sign_in"] is True


def test_email_goes_to_people_with_an_account_and_not_twice(team, monkeypatch):
    sent: list[dict] = []
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setattr(mail, "send_mail", lambda **kw: sent.append(kw))
    bob, boh = team["bob"]
    github_login(new_client(bob), monkeypatch, {**identity("carol", ACCOUNTS["carol"]), "email": "carol@example.com"})
    first = _invite(team, "carol").json()["invitation"]["id"]
    _invite(team, "dave")  # never signed in: no address
    mail.flush_mail()
    [message] = sent
    assert message["to"] == ["carol@example.com"] and message["subject"] == "[Alpha] bob invites you"
    assert "https://tickets.example.com/join" in message["text"] and "Secret plan" not in message["text"]
    bob.delete(f"/api/projects/{team['alpha']}/invitations/{first}", headers=boh)
    assert _invite(team, "carol").status_code == 201
    mail.flush_mail()
    assert len(sent) == 1


def test_deleting_a_project_deletes_its_invitations(team):
    admin, ah = team["admin"]
    beta = make_project(admin, ah, name="Beta", key_prefix="B")
    admin.post(f"/api/projects/{beta}/invitations", json={"login": "carol"}, headers=ah)
    assert admin.delete(f"/api/projects/{beta}?confirm=yes", headers=ah).status_code == 200
    db = open_database()
    assert db.execute("SELECT COUNT(*) AS n FROM project_invitations").fetchone()["n"] == 0
    db.close()


def test_the_username_lookup_reads_the_accounts_id_from_github(monkeypatch):
    seen: list[httpx.Request] = []
    answers = {"/users/carol": (200, {"id": 13, "login": "Carol", "type": "User", "avatar_url": "https://a/13"}),
               "/users/acme": (200, {"id": 50, "login": "acme", "type": "Organization"}),
               "/users/busy": (403, {"message": "rate limit"})}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status, body = answers.get(request.url.path, (404, {"message": "Not Found"}))
        return httpx.Response(status, json=body)

    transport = httpx.MockTransport(handler)
    assert users.github_account("carol", transport) == {"id": 13, "login": "Carol", "avatar_url": "https://a/13"}
    assert users.github_account("nobody", transport) is None and users.github_account("acme", transport) is None
    with pytest.raises(RuntimeError):
        users.github_account("busy", transport)
    assert str(seen[0].url) == "https://api.github.com/users/carol"
