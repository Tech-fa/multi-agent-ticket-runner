"""The first ticket that writes AGENTS.md and docs/knowledge (RUN-104). GitHub is a FakeGitHub."""

from __future__ import annotations

from _api_fixtures import client, env, join_and_approve, login_as, new_client, sign_in  # noqa: F401
from _github_fixtures import app_env, repo_routes  # noqa: F401
from ticket_runner.db import open_database
from ticket_runner.services.github_sync import poll_github
from ticket_runner.services.knowledge import layout_text


REPO = "acme/shop"


def _tree(paths: list[str]) -> list[dict]:
    entries = []
    seen = set()
    for path in paths:
        parts = path.split("/")
        for i in range(1, len(parts)):
            folder = "/".join(parts[:i])
            if folder not in seen:
                seen.add(folder)
                entries.append({"path": folder, "type": "tree", "sha": "t-" + folder, "size": 0})
        entries.append({"path": path, "type": "blob", "sha": "b-" + path, "size": 1})
    return entries


def _repo(files: dict[str, str] | None = None, empty: bool = False) -> dict:
    files = files or {}
    routes = repo_routes(REPO, files, tree=None if empty else _tree(list(files)))
    if empty:
        routes[f"GET /repos/{REPO}/git/trees/main"] = (409, {"message": "Git Repository is empty."})
    return routes


def _tickets(pid: int) -> list[dict]:
    db = open_database()
    try:
        return db.execute("SELECT ticket_key, summary, description, kind, status, queue_order FROM tickets WHERE project_id = :p ORDER BY id",
                          {"p": pid}).fetchall()
    finally:
        db.close()


def _project(pid: int) -> dict:
    db = open_database()
    try:
        return db.execute("SELECT * FROM projects WHERE id = :id", {"id": pid}).fetchone()
    finally:
        db.close()


def _create(client, h, **extra):
    body = {"name": "Shop", "key_prefix": "S", "github_repo": REPO, **extra}
    r = client.post("/api/projects", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["project"]["id"]


def test_layout_is_one_file_used_by_the_ticket_and_the_export(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"src/app.py": "print(1)\n"}))
    h = sign_in(client)
    pid = _create(client, h)
    tickets = _tickets(pid)
    assert len(tickets) == 1
    assert layout_text().strip() in tickets[0]["description"]
    files = client.get(f"/api/projects/{pid}/export").json()["files"]
    by_path = {f["path"]: f["content"] for f in files}
    assert "AGENTS.md" in by_path and by_path["CLAUDE.md"] == "@AGENTS.md\n"
    assert layout_text().strip() in by_path["AGENTS.md"]
    assert "docs/knowledge/README.md" in by_path


def test_a_repository_with_code_gets_the_full_first_ticket(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"src/app.py": "print(1)\n", "README.md": "# Shop\n"}))
    h = sign_in(client)
    pid = _create(client, h)
    tickets = _tickets(pid)
    assert len(tickets) == 1
    t = tickets[0]
    assert t["kind"] == "knowledge" and t["status"] == "todo"
    assert t["summary"] == "Write AGENTS.md and docs/knowledge"
    assert "from the code as it is now" in t["description"]
    assert "ticket-runner.yml" in t["description"]
    assert ".cursor/skills/" in t["description"]
    assert _project(pid)["knowledge_ticket_added"] == 1


def test_an_empty_repository_gets_the_short_first_ticket(client, app_env):  # noqa: F811
    app_env.routes.update(_repo(empty=True))
    h = sign_in(client)
    pid = _create(client, h)
    tickets = _tickets(pid)
    assert len(tickets) == 1
    assert "empty or has only a README" in tickets[0]["description"]
    assert "from the code as it is now" not in tickets[0]["description"]


def test_a_readme_only_repository_gets_the_short_first_ticket(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"README.md": "# Shop\n"}))
    h = sign_in(client)
    pid = _create(client, h)
    assert "empty or has only a README" in _tickets(pid)[0]["description"]


def test_both_files_present_gets_no_ticket(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"AGENTS.md": "# Shop\n", "docs/knowledge/README.md": "# Now\n", "src/app.py": "x"}))
    h = sign_in(client)
    pid = _create(client, h)
    assert _tickets(pid) == []
    assert _project(pid)["knowledge_ticket_added"] == 0
    listed = client.get(f"/api/projects/{pid}/knowledge").json()
    assert listed["missing_description"] is False
    assert listed["can_add_ticket"] is False


def test_only_agents_md_names_the_missing_knowledge_folder(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"AGENTS.md": "# Shop\n", "src/app.py": "x"}))
    h = sign_in(client)
    pid = _create(client, h)
    t = _tickets(pid)[0]
    assert t["summary"] == "Write docs/knowledge"
    assert "missing `docs/knowledge/`" in t["description"]
    assert "Keep `AGENTS.md`" in t["description"]


def test_only_knowledge_folder_names_the_missing_agents_file(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"docs/knowledge/README.md": "# Now\n", "src/app.py": "x"}))
    h = sign_in(client)
    pid = _create(client, h)
    t = _tickets(pid)[0]
    assert t["summary"] == "Write AGENTS.md"
    assert "missing `AGENTS.md`" in t["description"]
    assert "Keep `docs/knowledge/`" in t["description"]


def test_the_box_unticked_adds_no_ticket(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"src/app.py": "x"}))
    h = sign_in(client)
    pid = _create(client, h, write_knowledge=False)
    assert _tickets(pid) == []
    assert _project(pid)["knowledge_wanted"] == 0


def test_github_unreadable_at_create_then_readable_later(client, app_env):  # noqa: F811
    routes = repo_routes(REPO, {"src/app.py": "x"})
    routes.pop(f"GET /repos/{REPO}/git/trees/main", None)
    app_env.routes.update(routes)  # no tree: unreadable
    h = sign_in(client)
    pid = _create(client, h)
    assert _tickets(pid) == []
    assert _project(pid)["knowledge_check_pending"] == 1
    app_env.routes.update(_repo({"src/app.py": "x"}))
    db = open_database()
    try:
        from ticket_runner.services.github_app import app_client
        poll_github(db, app_client())
    finally:
        db.close()
    tickets = _tickets(pid)
    assert len(tickets) == 1 and tickets[0]["kind"] == "knowledge"
    assert _project(pid)["knowledge_check_pending"] == 0


def test_never_a_second_ticket_even_after_the_first_is_deleted(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"src/app.py": "x"}))
    h = sign_in(client)
    pid = _create(client, h)
    key = _tickets(pid)[0]["ticket_key"]
    r = client.delete(f"/api/tickets/{key}?confirm=1", headers=h)
    assert r.status_code == 200, r.text
    assert _tickets(pid) == []
    db = open_database()
    try:
        from ticket_runner.services.github_app import app_client
        from ticket_runner.services.knowledge import consider_knowledge_ticket
        from ticket_runner.services.projects import project_by_id
        consider_knowledge_ticket(db, project_by_id(db, pid), app_client())
    finally:
        db.close()
    assert _tickets(pid) == []
    again = client.post(f"/api/projects/{pid}/knowledge-ticket", headers=h)
    assert again.status_code == 400
    assert "already" in again.json()["error"]


def test_linking_a_repository_adds_the_ticket(client, app_env):  # noqa: F811
    app_env.routes.update(_repo({"src/app.py": "x"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Later", "key_prefix": "L"}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    assert _tickets(pid) == []
    r = client.put(f"/api/projects/{pid}", json={"github_repo": REPO}, headers=h)
    assert r.status_code == 200, r.text
    tickets = _tickets(pid)
    assert len(tickets) == 1 and tickets[0]["kind"] == "knowledge"


def test_owner_button_adds_the_ticket_and_a_member_cannot(client, app_env, monkeypatch):  # noqa: F811
    app_env.routes.update(_repo({"src/app.py": "x"}))
    admin = client
    ah = sign_in(admin)
    pid = _create(admin, ah, write_knowledge=False)
    assert _tickets(pid) == []
    view = admin.get(f"/api/projects/{pid}/github").json()
    assert view["knowledge"]["missing"] is True and view["knowledge"]["can_add"] is True
    listed = admin.get(f"/api/projects/{pid}/knowledge").json()
    assert listed["missing_description"] is True and listed["can_add_ticket"] is True

    member = new_client(admin)
    mh = login_as(member, monkeypatch, "pat", 42)
    join_and_approve(member, mh, admin, ah, pid, "member")
    refused = member.post(f"/api/projects/{pid}/knowledge-ticket", headers=mh)
    assert refused.status_code == 403
    member_view = member.get(f"/api/projects/{pid}/knowledge").json()
    assert member_view["missing_description"] is True and member_view["can_add_ticket"] is False

    added = admin.post(f"/api/projects/{pid}/knowledge-ticket", headers=ah)
    assert added.status_code == 200, added.text
    assert added.json()["key"]
    tickets = _tickets(pid)
    assert len(tickets) == 1 and tickets[0]["kind"] == "knowledge"
    again = admin.post(f"/api/projects/{pid}/knowledge-ticket", headers=ah)
    assert again.status_code == 400
