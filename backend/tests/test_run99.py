"""RUN-99: knowledge setting, briefs, done check, defaults, documents and export."""

from __future__ import annotations

import json

from _api_fixtures import client, env, sign_in  # noqa: F401
from _github_fixtures import INSTALLATION, FakeGitHub, app_env, make_client, repo_routes  # noqa: F401
from _jobs_fixtures import GOOD_BODY, member, ticket, user
from ticket_runner.db import fetch_one, open_database
from ticket_runner.services import jobs
from ticket_runner.services.briefs import draft_brief, implement_brief, review_brief
from ticket_runner.services.project_config import (
    apply_resolved_knowledge,
    config_json,
    default_config,
    defaults_hold_no_command,
    parse_config,
    refresh_project_config,
)
from ticket_runner.services.project_export import export_files, is_default_document
from ticket_runner.services.projects import create_project, list_project_documents, save_project_document

REPO = "acme/shop"


def test_defaults_hold_no_command_and_name_agents():
    d = default_config()
    assert defaults_hold_no_command(d)
    assert d.skills.always == ["AGENTS.md"]
    assert d.review.merge_method == "merge"
    assert d.test is None
    dumped = config_json(d)
    assert dumped["setup"] == [] and dumped["services"] == {"up": None, "down": None}


def test_one_key_keeps_the_other_defaults():
    c = parse_config("test: npm test\n")
    assert c.test == "npm test"
    assert c.skills.always == ["AGENTS.md"]
    assert c.review.merge_method == "merge"
    assert c.setup == [] and c.knowledge is None


def test_knowledge_false_and_old_skill_must_change_stay_valid():
    assert parse_config("knowledge: false\n").knowledge is False
    old = parse_config("pull_request:\n  skill_must_change: .agents/skills/project/SKILL.md\n")
    assert old.pull_request.skill_must_change == ".agents/skills/project/SKILL.md"
    assert old.knowledge is None


def _project(db) -> dict:
    db.execute("""INSERT INTO projects (name, directory, base_branch, checkout_skill, key_prefix, created_at, updated_at,
                   github_repo, installation_id) VALUES ('Shop', '', 'main', '', 'S', 'now', 'now', :r, :i)""",
               {"r": REPO, "i": INSTALLATION})
    return db.execute("SELECT * FROM projects ORDER BY id DESC LIMIT 1").fetchone()


def test_refresh_uses_docs_knowledge_only_when_the_folder_is_there(pg_database):
    db = open_database(pg_database)
    try:
        project = _project(db)
        files = {"AGENTS.md": "# hi\n"}
        fake = FakeGitHub(repo_routes(REPO, files))
        assert refresh_project_config(db, project, make_client(fake))["ok"]
        row = db.execute("SELECT config_json FROM projects WHERE id = :id", {"id": project["id"]}).fetchone()
        stored = json.loads(row["config_json"])
        assert stored["knowledge"] is False
        assert stored["skills"]["always"] == ["AGENTS.md"]

        files = {"AGENTS.md": "# hi\n", "docs/knowledge/README.md": "# Now\n", "docs/knowledge/tickets.md": "# T\n"}
        fake = FakeGitHub(repo_routes(REPO, files))
        project = db.execute("SELECT * FROM projects WHERE id = :id", {"id": project["id"]}).fetchone()
        assert refresh_project_config(db, project, make_client(fake))["ok"]
        stored = json.loads(db.execute("SELECT config_json FROM projects WHERE id = :id", {"id": project["id"]}).fetchone()["config_json"])
        assert stored["knowledge"] == "docs/knowledge/"
        assert "docs/knowledge/README.md" in stored["skills"]["always"]
        assert "docs/knowledge/" in stored["skills"]["when_relevant"]
    finally:
        db.close()


def test_knowledge_false_turns_the_folder_off(pg_database):
    db = open_database(pg_database)
    try:
        project = _project(db)
        files = {"ticket-runner.yml": "knowledge: false\n", "AGENTS.md": "# hi\n",
                 "docs/knowledge/README.md": "# Now\n"}
        fake = FakeGitHub(repo_routes(REPO, files))
        assert refresh_project_config(db, project, make_client(fake))["ok"]
        stored = json.loads(db.execute("SELECT config_json FROM projects WHERE id = :id", {"id": project["id"]}).fetchone()["config_json"])
        assert stored["knowledge"] is False
    finally:
        db.close()


def test_briefs_name_the_knowledge_readme_and_the_update_rule(pg_database):
    db = open_database(pg_database)
    try:
        pid = _project(db)["id"]
        people = user(db, "alice", 1)
        member(db, pid, people)
        t = ticket(db, pid, "S-1")
        project = fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": pid})
        config = config_json(apply_resolved_knowledge(default_config(), {"docs/knowledge/README.md"}))
        impl = implement_brief(db, project, t, config)
        assert "docs/knowledge/README.md" in impl
        assert "Read `docs/knowledge/README.md` first" in impl
        assert "update the matching page" in impl
        assert "## Knowledge" in impl
        rev = review_brief(db, project, t, config, solo=False)
        assert "Check that the knowledge pages match the changed code" in rev
        draft = draft_brief(db, project, {"id": 1, "requirement_ids": "", "note": ""}, config)
        assert "docs/knowledge/README.md" in draft
        off = implement_brief(db, project, t, config_json(default_config()))
        assert "Read `docs/knowledge/README.md` first" not in off
    finally:
        db.close()


def _done_team(pg_database, knowledge):
    db = open_database(pg_database)
    cfg = config_json(parse_config("test: npm test\npull_request:\n  skill_must_change: AGENTS.md\n"))
    cfg["knowledge"] = knowledge
    db.execute(
        """INSERT INTO projects (name, directory, base_branch, key_prefix, created_at, updated_at, github_repo,
              installation_id, runner_on, parallel, review_threshold, config_json)
           VALUES ('Shop', '', 'main', 'S', 'now', 'now', :repo, 777, 1, 2, 3, :cfg)""",
        {"repo": REPO, "cfg": json.dumps(cfg)},
    )
    pid = int(db.execute("SELECT id FROM projects ORDER BY id DESC LIMIT 1").fetchone()["id"])
    alice = user(db, "alice", 1)
    member(db, pid, alice)
    ticket(db, pid, "S-1")
    job = jobs.next_job(db, alice, "box", "claude", kinds=["implement"])
    return db, alice, job


def test_done_needs_a_knowledge_change_or_a_reason(pg_database):
    from _jobs_fixtures import changed, pr_obj, pr_routes
    from _github_fixtures import make_client as jobs_client

    db, alice, job = _done_team(pg_database, "docs/knowledge/")
    try:
        body = "## Testing\n\n`npm test`\n"
        client_gh = jobs_client(FakeGitHub(pr_routes(pr_obj(body=body), files=changed("AGENTS.md", "src/a.py"))))
        try:
            jobs.report_done(db, alice, job["run_id"], ["https://github.com/acme/shop/pull/5"], "npm test", lookup=client_gh)
            raise AssertionError("done should be refused")
        except ValueError as e:
            assert "docs/knowledge/" in str(e) and "## Knowledge" in str(e)

        empty = body + "\n## Knowledge\n\n"
        client_gh = jobs_client(FakeGitHub(pr_routes(pr_obj(body=empty), files=changed("AGENTS.md"))))
        try:
            jobs.report_done(db, alice, job["run_id"], ["https://github.com/acme/shop/pull/5"], "npm test", lookup=client_gh)
            raise AssertionError("empty Knowledge section should be refused")
        except ValueError as e:
            assert "## Knowledge" in str(e)

        reason = body + "\n## Knowledge\n\nThis ticket only renamed a local variable.\n"
        client_gh = jobs_client(FakeGitHub(pr_routes(pr_obj(body=reason), files=changed("AGENTS.md"))))
        out = jobs.report_done(db, alice, job["run_id"], ["https://github.com/acme/shop/pull/5"], "npm test", lookup=client_gh)
        assert out["status"] == "in_review"
    finally:
        db.close()


def test_done_accepts_a_knowledge_file_change(pg_database):
    from _jobs_fixtures import changed, pr_obj, pr_routes
    from _github_fixtures import make_client as jobs_client

    db, alice, job = _done_team(pg_database, "docs/knowledge/")
    try:
        body = "## Testing\n\n`npm test`\n"
        client_gh = jobs_client(FakeGitHub(pr_routes(pr_obj(body=body), files=changed("AGENTS.md", "docs/knowledge/tickets.md"))))
        out = jobs.report_done(db, alice, job["run_id"], ["https://github.com/acme/shop/pull/5"], "npm test", lookup=client_gh)
        assert out["status"] == "in_review"
    finally:
        db.close()


def test_skill_must_change_still_refuses_when_the_file_is_missing(pg_database):
    from _jobs_fixtures import changed, pr_obj, pr_routes
    from _github_fixtures import make_client as jobs_client

    db, alice, job = _done_team(pg_database, False)
    try:
        client_gh = jobs_client(FakeGitHub(pr_routes(pr_obj(body="## Testing\n\n`npm test`\n"), files=changed("src/a.py"))))
        try:
            jobs.report_done(db, alice, job["run_id"], ["https://github.com/acme/shop/pull/5"], "npm test", lookup=client_gh)
            raise AssertionError("skill_must_change should still refuse")
        except ValueError as e:
            assert "AGENTS.md" in str(e)
    finally:
        db.close()


def test_new_project_has_no_documents_and_export_moves_only_changed_ones(client):
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Plain", "key_prefix": "P"}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    assert client.get(f"/api/projects/{pid}").json()["documents"] == []

    db = open_database()
    save_project_document(db, pid, 0, "skill", "Ticket skill",
                          "Branch name is the ticket key. Open one pull request and report with the report command.\n")
    save_project_document(db, pid, 0, "knowledge", "Big picture",
                          "What this project is, how it is built, and the words it uses.\n")
    save_project_document(db, pid, 0, "knowledge", "Cart", "The cart keeps the items a shopper chose.\n")
    save_project_document(db, pid, 0, "skill", "Hours", "Open only on weekdays.\n")
    db.close()

    listed = client.get(f"/api/projects/{pid}").json()["documents"]
    assert {d["title"] for d in listed} == {"Ticket skill", "Big picture", "Cart", "Hours"}
    assert all(d["agents_read"] is False for d in listed)
    assert {d["title"] for d in listed if d["can_move"]} == {"Cart", "Hours"}

    files = {f["path"]: f["content"] for f in client.get(f"/api/projects/{pid}/export").json()["files"]}
    assert "ticket-runner.yml" not in files
    assert files["CLAUDE.md"] == "@AGENTS.md\n"
    assert "docs/knowledge/cart.md" in files
    assert "docs/hours.md" in files
    assert "docs/hours.md" in files["AGENTS.md"]
    assert "[cart.md](cart.md)" in files["docs/knowledge/README.md"]
    assert "[hours.md](hours.md)" not in files["docs/knowledge/README.md"]
    assert "Ticket skill" not in "".join(files)
    assert not any("big-picture" in p for p in files)


def test_old_ticket_skill_copy_is_still_the_default(client):
    from pathlib import Path

    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Old", "key_prefix": "O"}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    old = Path(__file__).with_name("fixtures").joinpath("old_ticket_skill.md").read_text()
    db = open_database()
    save_project_document(db, pid, 0, "skill", "Ticket skill", old)
    db.close()
    listed = client.get(f"/api/projects/{pid}").json()["documents"]
    assert listed[0]["default"] is True and listed[0]["can_move"] is False
    files = {f["path"]: f["content"] for f in client.get(f"/api/projects/{pid}/export").json()["files"]}
    assert "docs/ticket-skill.md" not in files
    assert "Standing instructions for one ticket" not in "".join(files.values())


def test_no_file_gives_the_defaults_in_the_job_and_the_brief(client, app_env):
    app_env.routes.update(repo_routes(REPO, {"AGENTS.md": "# Shop\n", "docs/knowledge/README.md": "# Now\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    db = open_database()
    try:
        people = user(db, "alice", 11)
        member(db, pid, people)
        ticket(db, pid, "S-1")
        job = jobs.next_job(db, people, "box", "claude", kinds=["implement"])
    finally:
        db.close()
    assert job is not None
    cfg = job["config"]
    assert "AGENTS.md" in cfg["skills"]["always"]
    assert "docs/knowledge/README.md" in cfg["skills"]["always"]
    assert cfg["review"]["merge_method"] == "merge"
    assert cfg["test"] is None
    assert cfg["setup"] == [] and cfg["cleanup"] == [] and cfg["after_merge"] == []
    assert cfg["services"] == {"up": None, "down": None}
    assert "Always read" in job["brief"] and "`AGENTS.md`" in job["brief"]
    assert "docs/knowledge/README.md" in job["brief"]
    assert "Take the test command from `AGENTS.md`" in job["brief"]
    assert "Take the build commands from `AGENTS.md`" in job["brief"]
    assert cfg["knowledge"] == "docs/knowledge/"


def test_github_panel_says_defaults_when_there_is_no_file(client, app_env):
    app_env.routes.update(repo_routes(REPO, {"AGENTS.md": "# Shop\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    view = client.get(f"/api/projects/{r.json()['project']['id']}/github").json()
    assert view["config"]["sha"] == ""
    assert view["config"]["defaults"] is True
    assert view["config"]["error"] == ""
    assert view["config"]["warnings"] == []
    assert view["config"]["json"]["setup"] == []
    assert view["config"]["from_file"] == []
