"""Ports of the tests/run.php tests that cover src/agent.php."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest
from _core_fixtures import project_storage, row, sample_work_items  # noqa: F401

from ticket_runner.db import memory_db
from ticket_runner.services.agent import (
    agent_command,
    agent_shell,
    apply_ticket_worktree,
    bug_prompt_block,
    install_skill_rule,
    path_belongs_to_ticket,
    prepare_ticket_worktree,
    repair_dirty_ticket_checkout,
    ticket_worktree_path,
)
from ticket_runner.services.projects import create_project
from ticket_runner.services.tickets import create_todo_ticket, load_ticket
from ticket_runner.services.workitems import import_work_items, list_epics, ticket_spec, work_item_meta

BASE_CONFIG = {
    "agent_bin": "agent",
    "cli_command": "/home/user/ticket-runner/backend/.venv/bin/ticket-runner",
    "app_root": "/home/user/ticket-runner",
    "repo_path": "/home/user/repo",
    "base_branch": "main",
    "skill_path": "/home/user/ticket-runner/docs/skill.md",
    "log_path": "/home/user/ticket-runner/data/agent.log",
}


@pytest.fixture
def app_root_tmp(tmp_path, monkeypatch):
    """Worktrees go under data/worktrees of the app root: keep them in a temp folder."""
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(root))
    return root


def git(repo, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(done.stdout + done.stderr)
    return done.stdout


def test_agent_command_names_the_ticket_the_github_helper_and_the_captured_test_run():
    config = dict(BASE_CONFIG, project_skill=".cursor/skills/internal-audit-agent/SKILL.md", app_password="secret-token")
    ticket = {"ticket_key": "T-12", "summary": "Fix the nightly export", "description": "Export drops the last row.", "help_note": ""}
    argv = agent_command(config, ticket)
    text = "\n".join(argv)
    assert argv[0] == "agent", "binary mismatch"
    assert "-p" in argv, "print mode missing"
    assert "--force" in argv, "unattended permission flag missing"
    assert "--trust" in argv, "trust flag missing"
    assert "--sandbox" in argv and "disabled" in argv, "sandbox not disabled"
    assert "--approve-mcps" in argv, "mcp approval flag missing"
    assert "chrome-devtools" in text and "## Browser check" in text, "browser check missing"
    assert "--workspace" in argv and "/home/user/repo" in argv, "workspace missing"
    assert "--add-dir" in argv and "/home/user/ticket-runner" in argv, "app dir missing"
    assert "T-12" in text, "ticket key missing"
    assert "Fix the nightly export" in text, "summary missing"
    assert "Export drops the last row." in text, "description missing"
    assert "/home/user/ticket-runner/backend/.venv/bin/ticket-runner report --key T-12" in text, "report command missing"
    assert "/home/user/ticket-runner/backend/.venv/bin/ticket-runner pr" in text, "pull request helper missing"
    assert "bin/report.php" not in text and "bin/pr.php" not in text and "bin/resource.php" not in text, "a PHP script is named"
    assert "--test-cmd" in text, "test command flag missing"
    assert "docs/skill.md" in text, "skill path missing"
    assert ".cursor/rules/skills.mdc" in text, "skills rule missing"
    assert "~/.cursor/skills/" in text, "workflow skills missing"
    assert "using-agent-skills" in text, "skill index missing"
    assert "main" in text, "base branch missing"
    assert "GitHub or Bitbucket" in text and "never copy a token" in text, "host and token rule missing"
    assert "stream-json" in argv, "conversation log format missing"
    assert "In review until the pull request is approved" in text, "review wait missing"
    auto = "\n".join(agent_command(dict(config, auto_approve=True), ticket))
    assert "auto-approves" in auto and "merged" in auto and "In review until" not in auto, "auto-approve prompt missing"
    assert "secret-token" not in text, "secret leaked into the agent command"
    shell = agent_shell(config, ticket)
    assert shlex.quote("/home/user/repo") in shell, "working directory is not the repo"
    assert shell.startswith("cd /home/user/repo && env -u GH_TOKEN nohup agent --workspace"), "shell line: " + shell[:80]


def test_skills_rule_is_in_the_checkout_before_the_agent_opens_it(tmp_path):
    repo = tmp_path / "rule"
    repo.mkdir(mode=0o700)
    config = {
        "repo_path": str(repo),
        "project_skill": ".cursor/skills/internal-audit-agent/SKILL.md",
        "skill_path": "/home/user/ticket-runner/docs/skill.md",
        "skill_template": "/home/user/ticket-runner/templates/project-skill/SKILL.md",
    }
    install_skill_rule(config)
    path = repo / ".cursor/rules/skills.mdc"
    text = path.read_text()
    assert "alwaysApply: true" in text, "rule is not always on"
    assert ".cursor/skills/internal-audit-agent/SKILL.md" in text, "project skill missing"
    assert "docs/skill.md" in text, "ticket skill missing"
    assert "~/.cursor/skills/" in text, "user skills missing"
    assert "~/.agents/skills/" in text, "agents skills missing"
    assert "using-agent-skills" in text, "skill index missing"
    assert "/home/user/ticket-runner" not in text, "machine path was written into the rule"
    path.chmod(0o400)
    try:
        install_skill_rule(config)
        unchanged = True
    except RuntimeError:
        unchanged = False
    assert unchanged, "unchanged rule was rewritten"
    with pytest.raises(RuntimeError):
        install_skill_rule(dict(config, repo_path=str(repo / "nope")))


def test_a_plain_ticket_prompt_names_its_dependencies():
    text = "\n".join(agent_command(dict(BASE_CONFIG, project_skill=".cursor/skills/internal-audit-agent/SKILL.md"), {
        "ticket_key": "T-1", "summary": "s", "description": "d", "depends_on": "WI-001,WI-003", "help_note": "",
    }))
    assert "Depends on (done before this ticket starts): WI-001, WI-003." in text, "dependency line missing"
    assert "Acceptance criteria. Each one" not in text, "plain ticket prompt listed acceptance criteria"


def test_agent_command_lists_attachment_paths():
    ticket = {
        "ticket_key": "T-3", "summary": "Use the mock", "description": "See the attached screen.", "help_note": "",
        "attachments": [{"filename": "screen.png", "path": "/tmp/screen.png"}],
    }
    text = "\n".join(agent_command(dict(BASE_CONFIG), ticket))
    assert "screen.png" in text and "/tmp/screen.png" in text, "attachment missing from the prompt"


def test_agent_command_carries_the_work_item_epic_and_project_skill():
    config = dict(
        BASE_CONFIG,
        project_skill=".cursor/skills/internal-audit-agent/SKILL.md",
        skill_template="/home/user/ticket-runner/templates/project-skill/SKILL.md",
        plan_path="/home/user/ticket-runner/docs/project-plan.md",
    )
    db = memory_db()
    import_work_items(db, sample_work_items())
    ticket = row(db, "WI-001")
    ticket["work_item"] = {"spec": ticket_spec(ticket), "epic": list_epics(db)["E01"], "meta": work_item_meta(db)}
    text = "\n".join(agent_command(config, ticket))
    for needle in ["work item WI-001", "E01 Foundations", "for reference only", "AC-1:", "AC-2:", "Threshold: 100%",
                   "Verification: unit: tests/x.py", "README checked", "CI is green.", "Out of scope", "Deploy", "REF-CPU",
                   "## Acceptance criteria", ".cursor/skills/internal-audit-agent/SKILL.md", ".cursor/rules/skills.mdc",
                   "~/.cursor/skills/", "templates/project-skill/SKILL.md", "docs/project-plan.md"]:
        assert needle in text, "prompt is missing " + needle
    ticket2 = row(db, "WI-002")
    ticket2["work_item"] = {"spec": ticket_spec(ticket2), "epic": list_epics(db)["E02"], "meta": work_item_meta(db)}
    text2 = "\n".join(agent_command(dict(config, big_picture_path="/home/user/ticket-runner/docs/big-picture.md"), ticket2))
    for needle in ["Why this item exists: First masking layer.", "What it must hand to later items: Typed spans.", "Builds on",
                   "WI-001 Scaffold: A repo and CI.", "Needed by", "WI-009 Later thing", "Terms used in this item:",
                   "Masking / masked: Replacing sensitive values with tokens.", "docs/big-picture.md"]:
        assert needle in text2, "context prompt is missing " + needle
    assert "Unused" not in text2, "prompt includes a glossary term the item does not use"
    plain = "\n".join(agent_command(config, {"ticket_key": "T-1", "summary": "s", "description": "", "help_note": ""}))
    assert "Acceptance criteria" not in plain, "plain ticket prompt mentions acceptance criteria"
    assert "SKILL.md" in plain, "plain ticket prompt is missing the project skill"


def test_a_ticket_works_in_its_own_worktree_and_the_branch_is_applied_when_it_is_done(tmp_path, app_root_tmp):
    repo = tmp_path / "worktree"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "README").write_text("base\n")
    git(repo, "add", "README")
    git(repo, "commit", "-m", "base")
    repo_s = str(repo)
    tree = prepare_ticket_worktree(repo_s, "main", "T-9")
    assert tree != repo_s and os.path.isdir(tree), "worktree was not created"
    assert tree.startswith(str(app_root_tmp) + "/data/worktrees/"), "worktree is outside the app data folder: " + tree
    assert git(tree, "rev-parse", "--abbrev-ref", "HEAD").strip() == "T-9", "worktree is on the wrong branch"
    Path(tree, "added.txt").write_text("from the ticket\n")
    git(tree, "add", "added.txt")
    git(tree, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "ticket")
    other = prepare_ticket_worktree(repo_s, "main", "T-8")
    assert other != tree and os.path.isdir(other), "a second ticket did not get its own worktree"
    apply_ticket_worktree(repo_s, "main", "T-9")
    assert not os.path.isdir(tree), "the worktree was left behind"
    assert (repo / "added.txt").is_file(), "the ticket branch was not applied to the project directory"
    assert (repo / "added.txt").read_text().strip() == "from the ticket", "applied content mismatch"
    assert os.path.isdir(other), "the other ticket worktree was removed"


def _dirty_repo(repo: Path, branch: str) -> None:
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "README").write_text("base\n")
    git(repo, "add", "README")
    git(repo, "commit", "-m", "base")
    git(repo, "checkout", "-b", branch)


def test_a_dirty_checkout_commits_ticket_work_and_stashes_the_rest(tmp_path):
    # Ported: path_belongs_to_ticket and repair_dirty_ticket_checkout. The PHP test reaches the repair through
    # release_runner_blocks, which also writes the note and the to-do status; that half is in test_runner.py.
    summary = "Git and guard: preflight, platform and pack guard rules"
    branch = ["api/src/core/git/guard.ts"]
    assert path_belongs_to_ticket("WI-3016", summary, "api/src/core/git/guard.ts", branch), "a file the branch already changed was rejected"
    assert path_belongs_to_ticket("WI-3016", summary, "api/src/core/git/preflight.ts", []), "a summary word in the path was rejected"
    assert path_belongs_to_ticket("WI-3016", summary, "docs/verification/WI-3016.md", []), "the ticket key was rejected"
    assert not path_belongs_to_ticket("WI-3016", summary, "docs/verification/WI-3014.md", []), "another ticket was kept"
    assert not path_belongs_to_ticket("WI-3016", summary, "web/package.json", []), "package.json matched pack"
    assert not path_belongs_to_ticket("WI-3016", summary, "web/src/views/Panel.vue", []), "an unrelated view was kept"

    repo = tmp_path / "dirty"
    _dirty_repo(repo, "WI-3016")
    (repo / "api/src/core/git").mkdir(parents=True)
    (repo / "api/src/core/git/guard.ts").write_text("guard\n")
    git(repo, "add", "api/src/core/git/guard.ts")
    git(repo, "commit", "-m", "WI-3016: git guard")
    (repo / "api/src/core/git/guard.ts").write_text("guard\nmore\n")
    (repo / "docs/verification").mkdir(parents=True)
    (repo / "web/src/views").mkdir(parents=True)
    (repo / "docs/verification/WI-3014.md").write_text("other\n")
    (repo / "web/src/views/Panel.vue").write_text("view\n")

    db = memory_db()
    project = create_project(db, "Demo", str(repo), "main", "", "WI")
    create_todo_ticket(db, summary, "Preflight and guard.", "WI", int(project["id"]))
    db.execute("UPDATE tickets SET ticket_key = 'WI-3016' WHERE ticket_key = 'WI-1'")
    assert repair_dirty_ticket_checkout(db, load_ticket(db, "WI-3016")) == "committed", "the dirty checkout was not repaired"
    assert git(repo, "status", "--porcelain").strip() == "", "the checkout was left dirty"
    assert "more" in (repo / "api/src/core/git/guard.ts").read_text(), "ticket work was not committed"
    assert not (repo / "docs/verification/WI-3014.md").is_file() and not (repo / "web/src/views/Panel.vue").is_file(), \
        "unrelated files were left in the checkout"
    assert "changes not part of WI-3016" in git(repo, "stash", "list"), "unrelated changes were not stashed"
    assert repair_dirty_ticket_checkout(db, load_ticket(db, "WI-3016")) == "clear", "a clean checkout was not clear"


def test_unrelated_dirty_changes_are_stashed_and_the_ticket_starts_over(tmp_path):
    # Ported: repair_dirty_ticket_checkout. The note and status change (release_runner_blocks) are in test_runner.py.
    repo = tmp_path / "stash"
    _dirty_repo(repo, "WI-9")
    git(repo, "commit", "--allow-empty", "-m", "WI-9: start")
    (repo / "web/src/views").mkdir(parents=True)
    (repo / "web/src/views/Panel.vue").write_text("view\n")
    db = memory_db()
    project = create_project(db, "Demo", str(repo), "main", "", "WI")
    create_todo_ticket(db, "Git and guard preflight", "", "WI", int(project["id"]))
    db.execute("UPDATE tickets SET ticket_key = 'WI-9' WHERE ticket_key = 'WI-1'")
    assert repair_dirty_ticket_checkout(db, load_ticket(db, "WI-9")) == "stashed", "unrelated changes were not cleared"
    assert not (repo / "web/src/views/Panel.vue").is_file(), "the unrelated file stayed in the checkout"
    assert git(repo, "status", "--porcelain").strip() == "", "the checkout was left dirty"


def test_a_bug_can_reference_the_ticket_it_is_in(tmp_path):
    # Ported: bug_prompt_block. bug_reference is tested in test_runner.py; the reference below has the shape it returns.
    log = tmp_path / "T-1.log"
    log.write_text('{"type":"assistant","message":{"content":[{"type":"text","text":"Added HazardService and the /hazards page."}]}}\n')
    ref = {
        "key": "T-1", "summary": "Add hazards", "status": "done", "description": "Hazard register.", "spec": "",
        "pr_urls": ["https://github.com/o/r/pull/7"], "help_note": "", "evidence": "Command: npm test\nResult: exit 0",
        "log_path": str(log), "log_bytes": log.stat().st_size, "last_words": ["Added HazardService and the /hazards page."],
        "repo": "", "base": "main", "commits": [],
    }
    block = bug_prompt_block({"ticket_key": "T-3", "bug_of": "T-1", "bug_ref": ref})
    for needle in ["bug in ticket T-1", "gh pr diff", str(log), "HazardService", "exit 0", "(1 KB,"]:
        assert needle in block, "prompt lacks " + needle
    assert bug_prompt_block({"bug_of": ""}) == "", "block for a normal ticket"
    assert "no longer on the board" in bug_prompt_block({"bug_of": "T-9", "bug_ref": None}), "missing ref"
    with_commits = bug_prompt_block({"bug_of": "T-1", "bug_ref": dict(ref, commits=["abc123 T-1: hazards"], log_path="", last_words=[])})
    assert "Commits on main that mention T-1" in with_commits and "- abc123 T-1: hazards" in with_commits, "commits missing"
    assert "agent log" not in with_commits, "a missing log was named"


def test_worktree_path_is_per_checkout_and_per_ticket(app_root_tmp, tmp_path):
    # Not a run.php test: pins the path shape the cleanup and report code rely on.
    a = ticket_worktree_path(str(tmp_path), "WI-1")
    assert a.startswith(str(app_root_tmp) + "/data/worktrees/") and a.endswith("/WI-1"), a
    assert ticket_worktree_path(str(tmp_path), "a b/é") .endswith("/a_b___"), "key is not made safe byte by byte"
    assert ticket_worktree_path(str(tmp_path), "WI-1") != ticket_worktree_path(str(tmp_path / "x"), "WI-1"), "checkouts share a folder"
