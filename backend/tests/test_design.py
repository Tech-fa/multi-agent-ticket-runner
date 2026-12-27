"""A project's design theme (services/design.py, routers/design.py): the `design:` field of ticket-runner.yml, the
cached design page, the design ticket from a starter theme or a description, the briefs, the gate on other
implement tickets, skipping, member proposals, and the starter themes themselves."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest

from _api_fixtures import client, env, sign_in  # noqa: F401
from _github_fixtures import FakeGitHub, app_env, contents, make_client, repo_routes  # noqa: F401
from _jobs_fixtures import REPO, at, member, project, row, ticket, user
from ticket_runner.db import fetch_one, open_database
from ticket_runner.services import design, jobs
from ticket_runner.services.project_config import ConfigError, config_json, parse_config, refresh_project_config
from ticket_runner.services.tokens import create_token

DESIGN_HTML = "<!DOCTYPE html><html><head><title>Shop design</title></head><body><h1>Shop</h1></body></html>"


# --- ticket-runner.yml ------------------------------------------------------------------------------------------

def test_config_design_default_custom_and_invalid():
    assert parse_config("").design == "docs/design.html"
    assert config_json(parse_config("design: ui/look.html\n"))["design"] == "ui/look.html"
    with pytest.raises(ConfigError) as e:
        parse_config("design: ../outside.html\n")
    assert "(design)" in str(e.value) and "relative path inside the repository" in str(e.value)
    with pytest.raises(ConfigError):
        parse_config("design: [a, b]\n")


# --- the cached design page -----------------------------------------------------------------------------------

@pytest.fixture
def db(pg_database):
    conn = open_database(pg_database)
    yield conn
    conn.close()


def _project_row(db, pid: int) -> dict:
    return fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": pid})


def test_refresh_caches_the_design_page_and_forgets_it_when_gone(db):
    pid = project(db)
    fake = FakeGitHub(repo_routes(REPO, {"ticket-runner.yml": "design: ui/look.html\n", "AGENTS.md": "x",
                                         "ui/look.html": DESIGN_HTML}))
    result = refresh_project_config(db, _project_row(db, pid), make_client(fake))
    assert result["ok"], result
    cached = design.cached_design(db, pid, content=True)
    assert cached["path"] == "ui/look.html" and cached["content"] == DESIGN_HTML
    state = design.design_state(db, _project_row(db, pid))
    assert state["state"] == "ready" and state["path"] == "ui/look.html"
    assert state["html_url"] == f"/api/projects/{pid}/design/page"

    # The file is removed from the repository: the copy goes too.
    del fake.routes[f"GET /repos/{REPO}/contents/ui/look.html"]
    refresh_project_config(db, _project_row(db, pid), make_client(fake))
    assert design.cached_design(db, pid) is None
    assert design.design_state(db, _project_row(db, pid))["state"] == "missing"


def test_a_design_page_that_cannot_be_read_keeps_the_copy(db):
    pid = project(db)
    fake = FakeGitHub(repo_routes(REPO, {"AGENTS.md": "x", "docs/design.html": DESIGN_HTML}))
    refresh_project_config(db, _project_row(db, pid), make_client(fake))
    assert design.cached_design(db, pid) is not None
    fake.routes[f"GET /repos/{REPO}/contents/docs/design.html"] = (500, {"message": "boom"})
    result = refresh_project_config(db, _project_row(db, pid), make_client(fake))
    assert result["ok"] and any("design page" in w for w in result["warnings"])
    assert design.cached_design(db, pid) is not None


# --- the design ticket ----------------------------------------------------------------------------------------

def test_design_ticket_from_a_theme(db):
    pid = project(db)
    ticket(db, pid, "S-91", queue_order=0)
    key = design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})["key"]
    t = row(db, key)
    assert t["kind"] == "design" and t["summary"] == "Design theme" and t["status"] == "todo"
    assert t["queue_order"] < 0  # ahead of S-1
    assert "clean-light" in t["description"] and "docs/design.html" in t["description"]
    p = _project_row(db, pid)
    assert json.loads(p["design_request"])["theme"] == "clean-light" and p["design_skipped"] == 0
    state = design.design_state(db, p)
    assert state["state"] == "pending" and state["ticket_key"] == key and state["request"] == {"theme": "clean-light"}


def test_design_ticket_from_a_description_and_its_checks(db):
    pid = project(db)
    p = _project_row(db, pid)
    with pytest.raises(ValueError, match="one of them"):
        design.set_design(db, p, {})
    with pytest.raises(ValueError, match="one of them"):
        design.set_design(db, p, {"theme": "clean-light", "description": "Something nice and bright"})
    with pytest.raises(ValueError, match="Unknown theme"):
        design.set_design(db, p, {"theme": "neon"})
    with pytest.raises(ValueError, match="at least 10"):
        design.set_design(db, p, {"description": "short"})
    with pytest.raises(ValueError, match="4000"):
        design.set_design(db, p, {"description": "x" * 4001})
    key = design.set_design(db, p, {"description": "Playful pastel colours, rounded corners, big friendly buttons."})["key"]
    assert "Playful pastel colours" in row(db, key)["description"]
    with pytest.raises(design.DesignTicketOpen, match=key):
        design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})
    # Once it is done, another one may be made (a new look).
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = :k", {"k": key})
    assert design.design_state(db, _project_row(db, pid))["state"] == "ready"
    design.set_design(db, _project_row(db, pid), {"theme": "warm-editorial"})


def test_a_project_without_a_repository_gets_no_design_ticket(db):
    pid = project(db, repo="")
    with pytest.raises(ValueError, match="GitHub repository"):
        design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})


# --- briefs ---------------------------------------------------------------------------------------------------

@pytest.fixture
def team(db):
    pid = project(db)
    people = {name: user(db, name, gid) for name, gid in (("alice", 1), ("bob", 2), ("olga", 3))}
    member(db, pid, people["olga"], "owner")
    member(db, pid, people["alice"])
    member(db, pid, people["bob"])
    return {"db": db, "pid": pid, **people}


def nxt(db, u, **kw):
    return jobs.next_job(db, u, "laptop", "claude", now=at(0), **kw)


def test_theme_design_brief_holds_the_whole_file(team):
    db, pid = team["db"], team["pid"]
    key = design.set_design(db, _project_row(db, pid), {"theme": "dark-dashboard"})["key"]
    job = nxt(db, team["alice"], kinds=["implement"])
    assert job["ticket"]["key"] == key
    brief = job["brief"]
    assert "Commit the starter theme below to `docs/design.html` as it is" in brief
    assert "`Shop`" in brief and "design: docs/design.html" in brief
    assert design.theme_html("dark-dashboard").strip() in brief


def test_described_design_brief_lists_what_to_produce(team):
    db, pid = team["db"], team["pid"]
    design.set_design(db, _project_row(db, pid), {"description": "Calm greens, lots of whitespace, a friendly serif."})
    brief = nxt(db, team["alice"], kinds=["implement"])["brief"]
    assert "> Calm greens, lots of whitespace, a friendly serif." in brief
    for part in ("CSS custom properties", "type scale", "spacing", "radii", "buttons", "inputs", "tables", "cards",
                 "navigation", "alerts", "empty states", "sample screen", "No external network assets"):
        assert part in brief, part
    assert "<!DOCTYPE html>" not in brief


def test_ready_design_adds_one_line_to_implement_and_review_briefs(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-91")
    implement = nxt(db, team["alice"], kinds=["implement"])["brief"]
    assert "Design:" not in implement  # no design yet
    db.execute("""INSERT INTO project_design_cache (project_id, path, sha, size, content, fetched_at)
                  VALUES (:p, 'docs/design.html', 'abc', 10, :c, 'now')""", {"p": pid, "c": DESIGN_HTML})
    ticket(db, pid, "S-92")
    implement = nxt(db, team["bob"], kinds=["implement"])["brief"]
    assert ("Design: `docs/design.html`. It is this project's look. Read it before you build or change any UI, "
            "and make the UI match it.") in implement
    ticket(db, pid, "S-93", "in_review", pr_urls=f"https://github.com/{REPO}/pull/5", author_user_id=int(team["alice"]["id"]),
           ci_state="passed", ci_since="2026-12-16T09:00:00+00:00")
    review = nxt(db, team["bob"], kinds=["review"])["brief"]
    assert "If the pull request changes UI, check it matches `docs/design.html`." in review


def test_design_ticket_review_brief_checks_it_against_the_request(team):
    db, pid = team["db"], team["pid"]
    key = design.set_design(db, _project_row(db, pid), {"description": "Bold black and yellow, chunky type."})["key"]
    db.execute("""UPDATE tickets SET status = 'in_review', pr_urls = :u, author_user_id = :a, ci_state = 'passed',
                  ci_since = '2026-12-16T09:00:00+00:00' WHERE ticket_key = :k""",
               {"u": f"https://github.com/{REPO}/pull/5", "a": int(team["alice"]["id"]), "k": key})
    review = nxt(db, team["bob"], kinds=["review"])["brief"]
    assert "adds the design page `docs/design.html`" in review and "matches the look described above" in review
    assert "Bold black and yellow" in review


# --- gating ---------------------------------------------------------------------------------------------------

def test_open_design_ticket_gates_other_implement_tickets(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-91")
    key = design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})["key"]
    assert design.design_gates(db, [pid]) == {pid: key}
    first = nxt(db, team["alice"], kinds=["implement"])
    assert first["ticket"]["key"] == key
    # The design ticket is taken: nothing else of this project is handed out (the parallel limit is 2).
    assert nxt(db, team["bob"], kinds=["implement"]) is None


def test_drafts_and_reviews_still_flow_while_gated(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-91")
    ticket(db, pid, "S-92", "in_review", pr_urls=f"https://github.com/{REPO}/pull/5", author_user_id=int(team["alice"]["id"]),
           ci_state="passed", ci_since="2026-12-16T09:00:00+00:00")
    key = design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})["key"]
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = :k", {"k": key})  # someone has it
    review = nxt(db, team["bob"])
    assert review["kind"] == "review" and review["ticket"]["key"] == "S-92"
    db.execute("""INSERT INTO drafts (project_id, requirement_ids, status, created_at, updated_at)
                  VALUES (:p, '["FR-01"]', 'queued', 'now', 'now')""", {"p": pid})
    draft = nxt(db, team["olga"])
    assert draft["kind"] == "draft"
    assert row(db, "S-91")["status"] == "todo"


def test_done_design_ticket_ungates(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-91")
    key = design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})["key"]
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = :k", {"k": key})
    assert design.design_gates(db, [pid]) == {}
    assert nxt(db, team["alice"], kinds=["implement"])["ticket"]["key"] == "S-91"


def test_never_gated_when_the_repository_has_the_design_page(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-91")
    design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})  # a restyle of an existing design
    db.execute("""INSERT INTO project_design_cache (project_id, path, sha, size, content, fetched_at)
                  VALUES (:p, 'docs/design.html', 'abc', 10, :c, 'now')""", {"p": pid, "c": DESIGN_HTML})
    assert design.design_gates(db, [pid]) == {}
    keys = {nxt(db, team["alice"], kinds=["implement"])["ticket"]["key"],
            nxt(db, team["bob"], kinds=["implement"])["ticket"]["key"]}
    assert "S-91" in keys


def test_skip_ungates_and_is_shown(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-91", queue_order=-5)
    design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})
    design.set_design_skipped(db, _project_row(db, pid), True)
    assert design.design_gates(db, [pid]) == {}
    assert design.design_state(db, _project_row(db, pid))["state"] == "skipped"
    db.execute("DELETE FROM tickets WHERE kind = 'design'")
    assert nxt(db, team["alice"], kinds=["implement"])["ticket"]["key"] == "S-91"
    design.set_design_skipped(db, _project_row(db, pid), False)
    assert design.design_state(db, _project_row(db, pid))["state"] == "missing"


def test_gate_is_per_project(team):
    db, pid = team["db"], team["pid"]
    other = project(db, name="Other", repo="acme/other", prefix="O")
    member(db, other, team["alice"])
    ticket(db, pid, "S-91")
    ticket(db, other, "O-91")
    design.set_design(db, _project_row(db, pid), {"theme": "clean-light"})
    from ticket_runner.services.tickets import claim_next_ticket

    claimed = claim_next_ticket(db, [other])
    assert claimed["ticket_key"] == "O-91"


# --- the API ----------------------------------------------------------------------------------------------------

@pytest.fixture
def shop(client, app_env):
    app_env.routes.update(repo_routes(REPO, {"ticket-runner.yml": "test: npm test\n", "AGENTS.md": "# A\n",
                                            "docs/knowledge/README.md": "# Now\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    conn = open_database()
    try:
        people = {}
        for login, gid, role in (("alice", 1, "member"), ("olga", 3, "owner")):
            u = user(conn, login, gid)
            _, token = create_token(conn, int(u["id"]), login + "-laptop")
            member(conn, pid, u, role)
            people[login] = {"Authorization": "Bearer " + token}
    finally:
        conn.close()
    return {"pid": pid, "admin": h, "fake": app_env, **people}


def test_api_themes_and_theme_pages(client, shop):
    r = client.get("/api/design-themes", headers=shop["olga"])
    assert r.status_code == 200
    themes = r.json()["themes"]
    assert [t["id"] for t in themes] == ["clean-light", "dark-dashboard", "warm-editorial"]
    assert all(t["name"] and t["description"] and t["preview_url"] == "/api/design-themes/" + t["id"] for t in themes)
    page = client.get("/api/design-themes/warm-editorial", headers=shop["olga"])
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "sandbox allow-scripts" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "SAMEORIGIN" and "Project name" in page.text
    assert client.get("/api/design-themes/nope", headers=shop["olga"]).status_code == 404


def test_api_owner_sets_up_a_design_and_409_when_open(client, shop):
    pid, o = shop["pid"], shop["olga"]
    state = client.get(f"/api/projects/{pid}/design", headers=o).json()
    assert state["design"]["state"] == "missing" and state["design"]["has_repo"] is True and state["can_edit"] is True
    r = client.post(f"/api/projects/{pid}/design", json={"theme": "clean-light"}, headers=shop["admin"])
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    assert r.json()["design"]["state"] == "pending" and r.json()["design"]["ticket_key"] == key
    r = client.post(f"/api/projects/{pid}/design", json={"description": "Something calm and readable please."}, headers=shop["admin"])
    assert r.status_code == 409 and key in r.json()["error"]
    r = client.post(f"/api/projects/{pid}/design", json={"description": "short"}, headers=shop["admin"])
    assert r.status_code in (400, 409)
    board = client.get(f"/api/projects/{pid}/board", headers=o).json()
    todo = next(c for c in board["columns"] if c["status"] == "todo")
    assert todo["tickets"][0]["key"] == key


def test_api_member_call_becomes_a_proposal(client, shop, monkeypatch):
    pid, a, o = shop["pid"], shop["alice"], shop["olga"]
    assert client.post(f"/api/projects/{pid}/design", json={"description": "Dark, techy, neon green accents."}, headers=a).status_code == 403
    from _api_fixtures import login_as, new_client
    alice = new_client(client)
    ah = login_as(alice, monkeypatch, "alice", 1)
    r = alice.post(f"/api/projects/{pid}/design", json={"description": "Dark, techy, neon green accents."}, headers=ah)
    assert r.status_code == 202, r.text
    proposal = r.json()["proposal"]
    assert proposal["kind"] == "design_set" and proposal["kind_label"] == "Set up the design theme"
    assert {"field": "description", "label": "The look", "value": "Dark, techy, neon green accents."} in proposal["fields"]
    assert client.get(f"/api/projects/{pid}/design", headers=a).json()["design"]["state"] == "missing"
    assert client.post(f"/api/projects/{pid}/design/skip", headers=a).status_code == 403
    r = client.post(f"/api/proposals/{proposal['id']}/approve", json={}, headers=shop["admin"])
    assert r.status_code == 200, r.text
    key = r.json()["proposal"]["result"]["key"]
    state = client.get(f"/api/projects/{pid}/design", headers=a).json()["design"]
    assert state["state"] == "pending" and state["ticket_key"] == key
    # A second proposal while it is open is refused when it is made.
    r = alice.post(f"/api/projects/{pid}/design", json={"theme": "clean-light"}, headers=ah)
    assert r.status_code == 409


def test_api_skip_and_unskip(client, shop):
    pid, o = shop["pid"], shop["olga"]
    r = client.post(f"/api/projects/{pid}/design/skip", headers=shop["admin"])
    assert r.status_code == 200 and r.json()["design"]["state"] == "skipped"
    r = client.delete(f"/api/projects/{pid}/design/skip", headers=shop["admin"])
    assert r.status_code == 200 and r.json()["design"]["state"] == "missing"


def test_api_serves_the_cached_design_page(client, shop):
    pid, o = shop["pid"], shop["olga"]
    assert client.get(f"/api/projects/{pid}/design/page", headers=o).status_code == 404
    shop["fake"].routes[f"GET /repos/{REPO}/contents/docs/design.html"] = contents("docs/design.html", DESIGN_HTML)
    r = client.post(f"/api/projects/{pid}/github/refresh", headers=shop["admin"])
    assert r.status_code == 200, r.text
    state = client.get(f"/api/projects/{pid}/design", headers=o).json()["design"]
    assert state["state"] == "ready" and state["html_url"] == f"/api/projects/{pid}/design/page"
    page = client.get(state["html_url"], headers=o)
    assert page.status_code == 200 and page.text == DESIGN_HTML
    assert "sandbox allow-scripts" in page.headers["content-security-policy"]


# --- the starter themes ------------------------------------------------------------------------------------------

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SVG_SELF = {"path", "rect", "circle", "line", "polyline", "polygon", "ellipse"}


class _Checker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.doctype = False
        self.tags: set[str] = set()
        self.ids: set[str] = set()
        self.urls: list[str] = []

    def handle_decl(self, decl: str) -> None:
        self.doctype = self.doctype or decl.lower() == "doctype html"

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        for name, value in attrs:
            if name == "id":
                self.ids.add(value or "")
            if name in ("src", "href", "srcset", "action", "poster", "data") and value:
                self.urls.append(value)
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.tags.add(tag)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"</{tag}> closes {self.stack[-1] if self.stack else 'nothing'}")
            return
        self.stack.pop()


@pytest.mark.parametrize("theme_id", [t["id"] for t in design.THEMES])
def test_starter_theme_is_valid_self_contained_html(theme_id):
    text = design.theme_html(theme_id)
    checker = _Checker()
    checker.feed(text)
    checker.close()
    assert checker.doctype, "no <!DOCTYPE html>"
    assert checker.errors == [] and checker.stack == [], (checker.errors, checker.stack)
    assert {"html", "head", "body", "title", "style", "nav", "main", "table", "button", "input", "select", "textarea"} <= checker.tags
    assert {"tokens", "components", "screen"} <= checker.ids
    assert "Project name" in text  # the placeholder the agent replaces
    # No network assets: no http(s) or protocol-relative URL in an attribute, a CSS url() or an @import.
    assert not [u for u in checker.urls if re.match(r"\s*(https?:)?//", u, re.I)]
    assert not re.search(r"url\(\s*['\"]?\s*(https?:)?//", text, re.I)
    assert "@import" not in text and "<script src" not in text.lower() and "<link" not in text.lower()
    assert not re.search(r"https?://", text), "no http(s) URL at all"
    for token in ("--bg", "--surface", "--ink", "--muted", "--border", "--accent", "--success", "--warning", "--danger",
                  "--space-1", "--radius-md", "--text-md"):
        assert token + ":" in text, token
    for cls in (".btn", ".input", ".card", ".alert", ".empty", ".nav", ".badge", ".table-wrap"):
        assert cls in text, cls


def test_needs_design_is_a_project_setting_from_creation(client, app_env):  # noqa: F811
    """A project with no UI says so when it is created: no design is asked for and its tickets never wait."""
    app_env.routes.update(repo_routes(REPO, {"ticket-runner.yml": "version: 1\n"}))
    h = sign_in(client)
    api = client.post("/api/projects", json={"name": "Api", "key_prefix": "A", "github_repo": REPO,
                                             "needs_design": False}, headers=h)
    assert api.status_code == 201, api.text
    project = api.json()["project"]
    assert project["needs_design"] is False
    pid = project["id"]
    assert client.get(f"/api/projects/{pid}/design", headers=h).json()["design"]["state"] == "skipped"
    # Changed later in the settings, both ways.
    r = client.put(f"/api/projects/{pid}", json={"needs_design": True}, headers=h)
    assert r.status_code == 200 and r.json()["project"]["needs_design"] is True
    assert client.get(f"/api/projects/{pid}/design", headers=h).json()["design"]["state"] == "missing"
    r = client.put(f"/api/projects/{pid}", json={"needs_design": False}, headers=h)
    assert r.json()["project"]["needs_design"] is False
    # The default is a UI project.
    shop = client.post("/api/projects", json={"name": "Web", "key_prefix": "W"}, headers=h).json()["project"]
    assert shop["needs_design"] is True
