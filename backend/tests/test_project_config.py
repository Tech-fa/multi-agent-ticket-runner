"""ticket-runner.yml: the schema, its precise errors, the requires entries, skill folder expansion and the
refresh through the (mocked) GitHub App."""

from __future__ import annotations

import json

import pytest

from _github_fixtures import INSTALLATION, FakeGitHub, contents, make_client, repo_routes
from ticket_runner.db import memory_db
from ticket_runner.services.project_config import (
    SKILL_MAX_BYTES,
    ConfigError,
    config_json,
    default_config,
    expand_skill_paths,
    parse_config,
    parse_requirement,
    project_skill,
    project_skills,
    refresh_project_config,
)

FULL = """version: 1
base_branch: main
requires:                 # trun checks; it never installs anything
  - git
  - node >= 20
  - docker
skills:
  always: [AGENTS.md, .agents/skills/project/SKILL.md]
  when_relevant: [.agents/skills/migrations/SKILL.md, docs/style.html]
setup: [npm ci]
test: npm test
services:
  up: docker compose up -d db
  down: docker compose down -v
cleanup: ['pkill -f "vite --port"']
pull_request:
  required_sections: [Testing, "## Acceptance criteria", Requirements]
  skill_must_change: .agents/skills/project/SKILL.md
review:
  merge_method: squash
"""


def test_valid_file_normalises():
    c = config_json(parse_config(FULL))
    assert c["requires"] == [{"name": "git", "op": None, "version": None}, {"name": "node", "op": ">=", "version": "20"},
                             {"name": "docker", "op": None, "version": None}]
    assert c["skills"] == {"always": ["AGENTS.md", ".agents/skills/project/SKILL.md"],
                           "when_relevant": [".agents/skills/migrations/SKILL.md", "docs/style.html"]}
    assert c["setup"] == ["npm ci"] and c["test"] == "npm test"
    assert c["services"] == {"up": "docker compose up -d db", "down": "docker compose down -v"}
    assert c["cleanup"] == ['pkill -f "vite --port"']
    assert c["pull_request"] == {"required_sections": ["Testing", "Acceptance criteria", "Requirements"],
                                 "skill_must_change": ".agents/skills/project/SKILL.md", "required_checks": []}
    assert c["review"] == {"merge_method": "squash", "user_test": None} and c["version"] == 1 and c["base_branch"] == "main"
    # A single command may be a string.
    assert parse_config("setup: npm ci\n").setup == ["npm ci"]


def test_defaults_when_missing_or_empty():
    d = config_json(default_config())
    assert d["skills"] == {"always": ["AGENTS.md"], "when_relevant": []}
    assert d["setup"] == [] and d["test"] is None and d["requires"] == [] and d["review"]["merge_method"] == "merge"
    assert d["knowledge"] is None
    assert d["cleanup"] == [] and d["after_merge"] == [] and d["services"] == {"up": None, "down": None}
    assert config_json(parse_config("")) == d
    assert config_json(parse_config("# only a comment\n")) == d


def _error(text: str) -> str:
    with pytest.raises(ConfigError) as e:
        parse_config(text)
    return str(e.value)


@pytest.mark.parametrize("text, expected", [
    ("version: 1\nfoo: bar\n", "ticket-runner.yml line 2 (foo): unknown field"),
    ("version: 2\n", "ticket-runner.yml line 1 (version): must be 1"),
    ("review:\n  merge_method: fast\n", "ticket-runner.yml line 2 (review.merge_method): must be 'merge', 'squash' or 'rebase'"),
    ("skills:\n  always: [AGENTS.md, ../secret]\n", "ticket-runner.yml line 2 (skills.always): Value error"),
    ("services:\n  up: [a, b]\n", "ticket-runner.yml line 2 (services.up): must be text"),
    ("pull_request: yes\n", "ticket-runner.yml line 1 (pull_request): must be a mapping of fields"),
    ("test: npm test\nsetup: {a: 1}\n", "ticket-runner.yml line 2 (setup): must be a list"),
    ("base_branch: 'bad branch'\n", "ticket-runner.yml line 1 (base_branch): 'bad branch' is not a branch name"),
    ("- just\n- a list\n", "ticket-runner.yml line 1: the file must be a mapping of fields"),
    ("version: 1\nskills:\n  always: [a\n", "ticket-runner.yml line 4: not valid YAML"),
    ("requires:\n  - git\n  - node ~> 20\n", "ticket-runner.yml line 3 (requires[1]): unknown operator '~>' in 'node ~> 20'"),
    ("requires:\n  - node >=\n", "ticket-runner.yml line 2 (requires[0]): 'node >=' needs a version"),
    ("requires: git\n", "ticket-runner.yml line 1 (requires): must be a list"),
])
def test_schema_errors_are_precise(text, expected):
    message = _error(text)
    if expected.endswith("Value error"):
        assert message.startswith(expected[: -len(" Value error")]) and "'../secret' must be a relative path" in message
    else:
        assert message.startswith(expected), message


def test_several_errors_are_all_listed():
    message = _error("version: 3\nreview:\n  merge_method: x\n")
    lines = message.splitlines()
    assert lines[0].startswith("ticket-runner.yml line 1 (version)") and lines[1].startswith("ticket-runner.yml line 3 (review.merge_method)")


def test_requires_ops():
    assert parse_requirement("git") == {"name": "git", "op": None, "version": None}
    for op in (">=", "<=", "==", "!=", ">", "<"):
        assert parse_requirement(f"python {op} 3.11") == {"name": "python", "op": op, "version": "3.11"}
    assert parse_requirement("node>=20") == {"name": "node", "op": ">=", "version": "20"}
    for bad in ("node ~> 20", "node => 20", "node ^ 2", "node = 2"):
        with pytest.raises(ValueError, match="unknown operator"):
            parse_requirement(bad)
    for bad in ("", "two words", "node >= x"):
        with pytest.raises(ValueError):
            parse_requirement(bad)


def test_skill_folder_expansion_and_limits():
    tree = [{"path": f"skills/s{i:02}.md", "type": "blob", "size": 10} for i in range(60)]
    tree += [{"path": "skills/big.md", "type": "blob", "size": SKILL_MAX_BYTES + 1},
             {"path": "skills/notes.txt", "type": "blob", "size": 5},
             {"path": "skills/sub", "type": "tree"},
             {"path": "skills/sub/deep.MD", "type": "blob", "size": 5}]
    files, warnings = expand_skill_paths([("AGENTS.md", "always"), ("skills/", "when_relevant"), ("AGENTS.md", "when_relevant")], tree)
    assert len(files) == 50 and files[0] == {"path": "AGENTS.md", "kind": "always", "size": None}
    assert all(f["path"].endswith((".md", ".MD")) for f in files)
    assert any("big.md is skipped" in w for w in warnings) and any("Only the first 50" in w for w in warnings)
    small, w2 = expand_skill_paths([("skills/sub/", "always"), ("empty/", "always")], tree)
    assert small == [{"path": "skills/sub/deep.MD", "kind": "always", "size": 5}] and w2 == ["empty/ has no .md files."]


def _project(db, repo="acme/shop", installation=INSTALLATION) -> dict:
    db.execute("""INSERT INTO projects (name, directory, base_branch, checkout_skill, key_prefix, created_at, updated_at,
                   github_repo, installation_id) VALUES ('Shop', '', 'main', '', 'S', 'now', 'now', :r, :i)""",
               {"r": repo, "i": installation})
    return db.execute("SELECT * FROM projects ORDER BY id DESC LIMIT 1").fetchone()


def test_refresh_missing_file_stores_defaults():
    db = memory_db()
    project = _project(db)
    fake = FakeGitHub(repo_routes("acme/shop", {"AGENTS.md": "# hi\n"}))
    result = refresh_project_config(db, project, make_client(fake))
    assert result["ok"] is True and result["sha"] == ""
    row = db.execute("SELECT * FROM projects WHERE id = :id", {"id": project["id"]}).fetchone()
    stored = json.loads(row["config_json"])
    expected = config_json(default_config())
    expected["knowledge"] = False
    assert stored == expected and row["config_error"] == ""
    assert row["config_checked_at"] != "" and row["default_branch"] == "main"
    assert json.loads(row["config_warnings"]) == []
    stored = json.loads(row["config_json"])
    assert stored["knowledge"] is False
    assert stored["setup"] == [] and stored["cleanup"] == [] and stored["after_merge"] == []
    assert stored["services"] == {"up": None, "down": None}
    assert [s["path"] for s in project_skills(db, int(project["id"]))] == ["AGENTS.md"]
    assert project_skill(db, int(project["id"]), "AGENTS.md")["content"] == "# hi\n"


def test_refresh_reads_folders_replaces_the_set_and_reports_errors():
    db = memory_db()
    project = _project(db, installation=None)
    tree = [{"path": "docs/skills/a.md", "type": "blob", "size": 3}, {"path": "docs/skills/b.md", "type": "blob", "size": 3}]
    config = "skills:\n  always: [AGENTS.md]\n  when_relevant: [docs/skills/, missing.md]\n"
    routes = repo_routes("acme/shop", {"ticket-runner.yml": config, "AGENTS.md": "x", "docs/skills/a.md": "a",
                                       "docs/skills/b.md": "b"}, tree=tree)
    fake = FakeGitHub(routes)
    result = refresh_project_config(db, project, make_client(fake))
    assert result["ok"] and result["skills"] == 3 and "missing.md was not found on main." in result["warnings"]
    pid = int(project["id"])
    assert db.execute("SELECT installation_id FROM projects WHERE id = :id", {"id": pid}).fetchone()["installation_id"] == INSTALLATION
    assert [(s["path"], s["kind"]) for s in project_skills(db, pid)] == [
        ("AGENTS.md", "always"), ("docs/skills/a.md", "when_relevant"), ("docs/skills/b.md", "when_relevant")]

    # The next refresh replaces the set.
    fake.routes["GET /repos/acme/shop/contents/ticket-runner.yml"] = contents("ticket-runner.yml", "skills:\n  always: [docs/skills/b.md]\n", "v2")
    project = db.execute("SELECT * FROM projects WHERE id = :id", {"id": pid}).fetchone()
    refresh_project_config(db, project, make_client(fake))
    assert [s["path"] for s in project_skills(db, pid)] == ["docs/skills/b.md"]

    # An invalid file: the error is stored, the config is cleared, the skills stay.
    fake.routes["GET /repos/acme/shop/contents/ticket-runner.yml"] = contents("ticket-runner.yml", "test: [1, 2]\n", "v3")
    result = refresh_project_config(db, project, make_client(fake))
    row = db.execute("SELECT * FROM projects WHERE id = :id", {"id": pid}).fetchone()
    assert result["ok"] is False and row["config_sha"] == "v3" and row["config_json"] == ""
    assert row["config_error"].startswith("ticket-runner.yml line 1 (test): must be text")
    assert [s["path"] for s in project_skills(db, pid)] == ["docs/skills/b.md"]

    # GitHub refuses: said plainly.
    fake.routes["GET /repos/acme/shop"] = (403, {"message": "Resource not accessible by integration"})
    result = refresh_project_config(db, project, make_client(fake))
    assert result["ok"] is False and "Resource not accessible by integration" in result["error"]


def test_refresh_when_app_not_installed():
    db = memory_db()
    project = _project(db, installation=None)
    fake = FakeGitHub(repo_routes("acme/shop", installed=False))
    result = refresh_project_config(db, project, make_client(fake))
    assert result["ok"] is False and "not installed" in result["error"]


def test_review_user_test_is_kept_trimmed_and_optional():
    from ticket_runner.services.project_config import config_json, parse_config

    c = config_json(parse_config("review:\n  user_test: |\n    npm run dev\n    Open http://localhost:5173\n"))
    assert c["review"]["user_test"] == "npm run dev\nOpen http://localhost:5173"
    assert config_json(parse_config("review:\n  user_test: '  '\n"))["review"].get("user_test") is None
