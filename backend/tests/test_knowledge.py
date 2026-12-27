"""Project knowledge pages: read at the base branch, refreshed after a push, limits, path checks, members only."""

from __future__ import annotations

import json

import pytest

from _api_fixtures import client, env, join_and_approve, login_as, new_client, sign_in  # noqa: F401
from _github_fixtures import INSTALLATION, FakeGitHub, app_env, contents, make_client, repo_routes  # noqa: F401
from ticket_runner.db import open_database
from ticket_runner.services import github_sync
from ticket_runner.services.knowledge import (
    KNOWLEDGE_MAX_BYTES,
    KNOWLEDGE_MAX_FILES,
    cached_page,
    cached_pages,
    resolve_page_path,
)
from ticket_runner.services.project_config import parse_config, refresh_project_config

REPO = "acme/shop"
README = """# How this project behaves

- [Emails](notifications.md)
- [Tickets](tickets.md)
- [Outside](../secret.md)
"""
PAGES = {
    "ticket-runner.yml": "knowledge: docs/knowledge/\n",
    "AGENTS.md": "# A\n",
    "docs/knowledge/README.md": README,
    "docs/knowledge/notifications.md": "# Email notifications\n\nOwners get mail.\n",
    "docs/knowledge/tickets.md": "# Tickets\n\nSee [emails](notifications.md).\n",
    "docs/secret.md": "nope\n",
}


def _tree(files: dict[str, str], extra: list[dict] | None = None) -> list[dict]:
    entries = [{"path": path, "type": "blob", "size": len(text.encode()), "sha": "sha-" + path, "mode": "100644"}
               for path, text in files.items()]
    return entries + (extra or [])


def _refresh(db, pid: int, fake: FakeGitHub) -> dict:
    project = db.execute("SELECT * FROM projects WHERE id = :id", {"id": pid}).fetchone()
    return refresh_project_config(db, project, make_client(fake))


@pytest.fixture
def db(pg_database):
    conn = open_database(pg_database)
    yield conn
    conn.close()


def _project(db, repo=REPO) -> int:
    db.execute("""INSERT INTO projects (name, directory, base_branch, checkout_skill, key_prefix, created_at, updated_at,
                   github_repo, installation_id) VALUES ('Shop', '', 'main', '', 'S', 'now', 'now', :r, :i)""",
               {"r": repo, "i": INSTALLATION})
    return int(db.execute("SELECT id FROM projects ORDER BY id DESC LIMIT 1").fetchone()["id"])


def test_knowledge_setting_defaults_and_refuses_a_path_outside_the_repo():
    assert parse_config("").knowledge is None
    assert parse_config("knowledge: false\n").knowledge is False
    assert parse_config("knowledge: docs/guide\n").knowledge == "docs/guide/"
    with pytest.raises(Exception):
        parse_config("knowledge: ../secret\n")


def test_pages_are_read_at_the_base_branch_in_readme_order(db):
    pid = _project(db)
    files = dict(PAGES)
    fake = FakeGitHub(repo_routes(REPO, files, tree=_tree(files)))
    result = _refresh(db, pid, fake)
    assert result["ok"], result
    pages = cached_pages(db, pid, content=True)
    assert [p["path"] for p in pages] == [
        "docs/knowledge/README.md", "docs/knowledge/notifications.md", "docs/knowledge/tickets.md"]
    assert [p["title"] for p in pages] == ["How this project behaves", "Emails", "Tickets"]
    assert cached_page(db, pid, "docs/secret.md") is None
    row = db.execute("SELECT knowledge_commit FROM projects WHERE id = :id", {"id": pid}).fetchone()
    assert row["knowledge_commit"] == "commit-main"
    assert any("git/trees/main" in p for p in fake.paths())
    assert any("contents/docs/knowledge/tickets.md" in p for p in fake.paths())


def test_a_push_to_the_base_branch_refreshes_the_pages(client, app_env):
    files = dict(PAGES)
    app_env.routes.update(repo_routes(REPO, files, tree=_tree(files)))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    listed = client.get(f"/api/projects/{pid}/knowledge").json()
    assert [p["path"] for p in listed["pages"]] == [
        "docs/knowledge/README.md", "docs/knowledge/notifications.md", "docs/knowledge/tickets.md"]

    files["docs/knowledge/tickets.md"] = "# Tickets now\n\nChanged.\n"
    files["docs/knowledge/permissions.md"] = "# Permissions\n"
    app_env.routes.update(repo_routes(REPO, files, tree=_tree(files)))
    app_env.routes[f"GET /repos/{REPO}/commits/main"] = {"sha": "commit-after-push"}
    raw_payload = {"ref": "refs/heads/main", "repository": {"full_name": REPO}, "installation": {"id": INSTALLATION}}
    from _github_fixtures import signed
    raw, sig = signed(raw_payload)
    push = client.post("/api/github/webhook", content=raw, headers={
        "X-GitHub-Event": "push", "X-GitHub-Delivery": "know-1", "X-Hub-Signature-256": sig,
        "Content-Type": "application/json"})
    assert push.status_code == 200, push.text
    db = open_database()
    try:
        github_sync.poll_github(db, __import__("ticket_runner.services.github_app", fromlist=["app_client"]).app_client())
    finally:
        db.close()
    listed = client.get(f"/api/projects/{pid}/knowledge").json()
    assert listed["commit"] == "commit-after-push"
    titles = {p["path"]: p["title"] for p in listed["pages"]}
    assert "docs/knowledge/permissions.md" in titles
    page = client.get(f"/api/projects/{pid}/knowledge/docs/knowledge/tickets.md").json()
    assert "Tickets now" in page["content"]


def test_limits_skip_extra_and_large_files_and_say_so(db):
    pid = _project(db)
    files = {"ticket-runner.yml": "knowledge: docs/knowledge/\n", "AGENTS.md": "x"}
    extra = []
    for i in range(KNOWLEDGE_MAX_FILES + 3):
        path = f"docs/knowledge/p{i:02}.md"
        files[path] = f"# P{i}\n"
    extra.append({"path": "docs/knowledge/huge.md", "type": "blob", "size": KNOWLEDGE_MAX_BYTES + 10, "mode": "100644"})
    extra.append({"path": "docs/knowledge/link.md", "type": "blob", "size": 10, "mode": "120000"})
    extra.append({"path": "docs/knowledge/notes.txt", "type": "blob", "size": 4, "mode": "100644"})
    fake = FakeGitHub(repo_routes(REPO, files, tree=_tree(files, extra)))
    result = _refresh(db, pid, fake)
    assert result["ok"], result
    pages = cached_pages(db, pid)
    assert len(pages) == KNOWLEDGE_MAX_FILES
    assert all(p["path"].endswith(".md") for p in pages)
    assert cached_page(db, pid, "docs/knowledge/huge.md") is None
    warnings = json.loads(db.execute("SELECT knowledge_warnings FROM projects WHERE id = :id", {"id": pid}).fetchone()["knowledge_warnings"])
    assert any("larger than 200 KB" in w for w in warnings)
    assert any("Only the first 50" in w for w in warnings)
    assert any("link.md" in w for w in warnings)


def test_a_path_outside_the_folder_is_refused(client, app_env):
    files = dict(PAGES)
    app_env.routes.update(repo_routes(REPO, files, tree=_tree(files)))
    h = sign_in(client)
    pid = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h).json()["project"]["id"]
    assert resolve_page_path("../secret.md", "docs/knowledge/") is None
    assert resolve_page_path("docs/secret.md", "docs/knowledge/") is None
    r = client.get(f"/api/projects/{pid}/knowledge/docs/secret.md")
    assert r.status_code == 400 and "outside" in r.json()["error"]
    r = client.get(f"/api/projects/{pid}/knowledge/docs/knowledge/../../secret.md")
    assert r.status_code in (400, 404)
    ok = client.get(f"/api/projects/{pid}/knowledge/docs/knowledge/tickets.md")
    assert ok.status_code == 200 and "Tickets" in ok.json()["content"]


def test_a_person_who_is_not_a_member_gets_nothing(client, app_env, monkeypatch):
    files = dict(PAGES)
    app_env.routes.update(repo_routes(REPO, files, tree=_tree(files)))
    admin = client
    ah = sign_in(admin)
    pid = admin.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=ah).json()["project"]["id"]
    member = new_client(client)
    mh = login_as(member, monkeypatch, "alice", 21)
    join_and_approve(member, mh, admin, ah, pid)
    assert member.get(f"/api/projects/{pid}/knowledge").status_code == 200
    outsider = new_client(client)
    login_as(outsider, monkeypatch, "carol", 22)
    assert outsider.get(f"/api/projects/{pid}/knowledge").status_code == 404
    assert outsider.get(f"/api/projects/{pid}/knowledge/docs/knowledge/tickets.md").status_code == 404
    assert outsider.get(f"/api/projects/{pid}/knowledge").json() == {"error": "That project does not exist."}
