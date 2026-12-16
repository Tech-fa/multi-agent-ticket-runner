"""Ports of the tests/run.php tests that cover src/prverify.php."""

import json
import os
import subprocess

import pytest

from ticket_runner.db import memory_db
from ticket_runner.services.agent import agent_command, run_after_merge_commands, ticket_worktree_path
from ticket_runner.services.projects import create_project, project_by_id, save_project_document
from ticket_runner.services.tickets import create_todo_ticket, load_ticket
from ticket_runner.services.prverify import (
    browser_check_evidence,
    browser_check_problems,
    case_clash_problems,
    changes_need_browser_check,
    conflict_marker_problems,
    declared_after_merge_commands,
    declared_app_start_command,
    declared_browser_check_paths,
    declared_build_commands,
    declared_cleanup_commands,
    declared_pr_sections,
    declared_section_problems,
    evidence_published,
    latest_run_log,
    pull_request_problems,
    tracked_paths,
)


def sample_body(command: str = "php tests/run.php") -> str:
    return f"Fixes the queue.\n\n## Testing\n\n`{command}`\n"


def test_pull_request_checks_reject_bad_urls_missing_and_closed_prs_and_a_body_without_the_command():
    command = "php tests/run.php"
    records = {
        "https://github.com/o/r/pull/1": {"state": "OPEN", "body": sample_body(command)},
        "https://github.com/o/r/pull/2": {"state": "CLOSED", "body": sample_body(command)},
        "https://github.com/o/r/pull/3": {"state": "MERGED", "body": sample_body(command)},
        "https://github.com/o/r/pull/4": {"state": "OPEN", "body": "No testing section"},
    }
    lookup = records.get
    assert pull_request_problems(["https://github.com/o/r/pull/1", "https://github.com/o/r/pull/3"], command, lookup) == [], "open and merged are fine"
    assert len(pull_request_problems(["https://github.com/o/r/pull/2"], command, lookup)) == 1, "closed rejected"
    assert len(pull_request_problems(["https://github.com/o/r/pull/9"], command, lookup)) == 1, "missing rejected"
    assert len(pull_request_problems(["https://gitlab.com/o/r/-/merge_requests/1", "not a url"], command, lookup)) == 2, "bad urls rejected"
    assert len(pull_request_problems(["https://bitbucket.org/o/r/pull-requests/1"], command, lookup)) == 1, "unreadable bitbucket pr accepted"
    assert len(pull_request_problems(["https://github.com/o/r/pull/4"], command, lookup)) == 1, "missing testing section rejected"
    assert evidence_published(command, [sample_body(command)]) is True, "published evidence not found"
    assert evidence_published("other", [sample_body(command)]) is False, "wrong command matched"


def test_acceptance_criteria_section_and_project_skill_change_are_checked():
    # Ported: the two pull_request_problems checks. acceptance_body_problems and project_skill_problems
    # belong to workitems.py and are tested there.
    def lookup(url):
        return {"state": "OPEN", "body": "## Testing\n\n`php tests/run.php`\n"}

    assert pull_request_problems(["https://github.com/o/r/pull/1"], "php tests/run.php", lookup) == [], "plain pr rejected"
    pytest.importorskip("ticket_runner.services.workitems")
    assert pull_request_problems(["https://github.com/o/r/pull/1"], "php tests/run.php", lookup, ["AC-1"]) != [], "pr without criteria section accepted"


def test_requirements_the_agent_sees_them_the_criteria_name_them_and_the_pull_request_must_cover_them():
    # Ported: the last check only (pull_request_problems). The rest is workitems.py.
    pytest.importorskip("ticket_runner.services.workitems")

    def lookup(url):
        return {"state": "OPEN", "body": "## Testing\nphp tests/run.php\n\n## Acceptance criteria\nAC-1 AC-2\n"}

    problems = pull_request_problems(["https://github.com/o/r/pull/1"], "php tests/run.php", lookup, ["AC-1", "AC-2"], ["FR-REG-04"])
    assert "## Requirements" in " ".join(problems), "report check ignores requirements"


def _declared_prompt(tmp_path, name: str, title: str, skill: str) -> str:
    (tmp_path / name).write_text(skill)
    return "\n".join(agent_command({
        "agent_bin": "agent", "php_binary": "/usr/bin/php", "app_root": "/tr", "repo_path": "/repo",
        "base_branch": "main", "skill_path": "/tr/docs/skill.md",
        "documents": [{"role": "skill", "title": title, "path": str(tmp_path / name)}],
    }, {"ticket_key": "FS-9", "summary": "Add hazards", "description": "", "help_note": ""}))


def test_a_project_skill_can_require_a_pull_request_section(tmp_path):
    skill = "# Agent helper\n\nRequired pull request section: `## Agent helper`\n"
    assert declared_pr_sections([skill, "no rule here\n", skill]) == ["Agent helper"], "declared sections"
    assert declared_pr_sections(["Required pull request section: ## Browser check\n"]) == ["Browser check"], "without backticks"
    good = "## Testing\n\n`npm test`\n\n## Agent helper\n\n- `POST /hazards`: in /docs-json.\n"
    assert declared_section_problems(["Agent helper"], [good]) == [], "good body refused"
    assert declared_section_problems(["Agent helper"], ["## Testing\n\n`npm test`\n"]) != [], "missing section accepted"
    assert declared_section_problems(["Agent helper"], ["## Agent helper\n\n## Testing\n\n`npm test`\n"]) != [], "empty section accepted"
    assert declared_section_problems(["Agent helper"], ["## Agent helpers\n\nx\n"]) != [], "a different heading accepted"
    assert declared_section_problems(["Agent helper"], ["## Agent helper\r\n\r\n- x\r\n"]) == [], "CRLF body refused"
    assert "`## Agent helper`" in _declared_prompt(tmp_path, "helper.md", "Agent helper coverage", skill), \
        "prompt does not name the required section"


def test_a_project_skill_can_require_build_commands(tmp_path):
    # Ported: declared_build_commands and the agent_command prompt. The capture_command tick check (a 31 second
    # sleep) belongs to evidence.py and is not here.
    skill = "# Build\n\nRequired build command: `cd web_backend && npm run build`\nRequired build command: `cd web_dashboard && npm run build`\n"
    assert declared_build_commands([skill, "none\n", skill]) == ["cd web_backend && npm run build", "cd web_dashboard && npm run build"], "build commands"
    assert declared_build_commands(["Required build command: npm run build\n"]) == [], "needs backticks"
    assert "`cd web_dashboard && npm run build`" in _declared_prompt(tmp_path, "build.md", "Build check", skill), \
        "prompt does not name the build"


def test_report_refuses_files_that_differ_only_by_case(tmp_path):
    assert case_clash_problems(["docs/SKILL.md", "docs/a.md", "docs/skill.md"]) != [], "clash accepted"
    assert "docs/skill.md" in case_clash_problems(["docs/SKILL.md", "docs/skill.md"])[0], "clash not named"
    assert case_clash_problems(["docs/SKILL.md", "web/SKILL.md", "docs/a.md"]) == [], "different folders refused"
    assert tracked_paths(str(tmp_path / "no-such-repo")) is None, "missing repo"


def test_after_merge_commands_run_in_the_ticket_checkout_and_failures_land_on_the_ticket(tmp_path, monkeypatch):
    skill = "Required build command: `npm run build`\nAfter merge command: `cd web_backend && bash check.sh --apply coding_db`\n"
    assert declared_after_merge_commands([skill, skill, "none\n"]) == ["cd web_backend && bash check.sh --apply coding_db"], "after merge commands"
    assert declared_build_commands([skill]) == ["npm run build"], "build commands mixed up"
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(tmp_path / "app"))
    monkeypatch.setenv("PROJECT_STORAGE", str(tmp_path / "storage"))
    repo = tmp_path / "aftermerge"
    repo.mkdir(mode=0o700)
    db = memory_db()
    project = create_project(db, "Gamma", str(repo), "main", "", "G")
    pid = int(project["id"])
    t = create_todo_ticket(db, "Add table", "x", "G", pid)
    checkout = ticket_worktree_path(str(repo), t["ticket_key"])
    os.makedirs(checkout, mode=0o700)
    save_project_document(db, pid, 0, "skill", "Migrations", "After merge command: `touch merged.txt`\n")
    run_after_merge_commands(db, project_by_id(db, pid), t["ticket_key"])
    assert os.path.isfile(checkout + "/merged.txt"), "command did not run in the checkout"
    assert load_ticket(db, t["ticket_key"])["help_note"].strip() == "", "success left a note"
    save_project_document(db, pid, 0, "skill", "Broken", "After merge command: `ls /no-such-dir-for-tr-test`\n")
    run_after_merge_commands(db, project_by_id(db, pid), t["ticket_key"])
    assert "After merge command failed" in load_ticket(db, t["ticket_key"])["help_note"], "failure not noted"


def _ev(tool: str, args, text: str, error: bool = False) -> str:
    return json.dumps({"type": "tool_call", "subtype": "completed", "tool_call": {"mcpToolCall": {
        "args": {"name": "chrome-devtools-" + tool, "args": args, "toolName": tool, "serverIdentifier": "chrome-devtools"},
        "result": {"success": {"content": [{"text": {"text": text}}], "isError": error}},
    }}}) + "\n"


def test_browser_check_evidence_comes_from_chrome_devtools_calls_in_the_latest_run():
    login = _ev("navigate_page", {"url": "http://127.0.0.1:5000/risk"}, "## Pages\n1: App (http://127.0.0.1:5000/login?redirect=/risk) [selected]")
    console = _ev("list_console_messages", [], "## Console messages")
    page = _ev("navigate_page", {"url": "http://127.0.0.1:5000/risk"}, "## Pages\n1: Risk (http://127.0.0.1:5000/risk) [selected]")
    click = _ev("click", {"uid": "1_4"}, "ok")
    network = _ev("list_network_requests", [], "## Network requests")
    remote = _ev("navigate_page", [], "## Pages\n1: X (https://example.com/a) [selected]")

    seen = browser_check_evidence(login + console)
    assert not seen["page"] and seen["console"], "a sign-in page counted as an app page"
    assert browser_check_problems(login + console, "x") != [], "sign-in only passed"
    assert not browser_check_evidence(remote)["page"], "a remote site counted"
    assert not browser_check_evidence(_ev("navigate_page", [], "1: R (http://127.0.0.1:5000/risk) [selected]", True))["page"], "a failed call counted"
    full = login + page + click + console + network
    assert browser_check_problems(full, "x") == [], "a full check was refused"
    signed_in = _ev("click", {"uid": "1_13"}, "Successfully clicked on the element Page navigated to http://localhost:3003/plan/legal-register within the same tab.")
    assert browser_check_evidence(signed_in)["pages"] == ["http://localhost:3003/plan/legal-register"], "navigation after a click not read"
    snap = _ev("take_snapshot", [], 'uid=1_0 RootWebArea "Docs" url="http://localhost:3003/login?redirect=/x"')
    assert not browser_check_evidence(snap)["page"], "a sign-in snapshot counted"
    helper = _ev("evaluate_script", {"function": "() => window.__appControl.set_fields({a:1})"}, "ok")
    assert browser_check_evidence(helper)["acted"], "the agent helper did not count as acting"
    old = "[2026-01-01T00:00:00+00:00] FS-1 started\n" + full + "[2026-01-02T00:00:00+00:00] FS-1 started\n" + login
    assert browser_check_problems(latest_run_log(old), "x") != [], "an earlier run counted"
    skill = "Required browser check for changes in: `web_dashboard/src/`, `web_backend/src/`\nApp start command: `bash app.sh start`\nTicket cleanup command: `bash app.sh drop --key {key}`\n"
    assert declared_browser_check_paths([skill]) == ["web_dashboard/src/", "web_backend/src/"], "paths"
    assert declared_app_start_command([skill]) == "bash app.sh start", "start command"
    assert declared_cleanup_commands([skill]) == ["bash app.sh drop --key {key}"], "cleanup command"
    assert changes_need_browser_check(["web_backend/src/a.ts"], ["web_backend/src/"]), "backend change"
    assert not changes_need_browser_check(["docs/a.md", "web_backend/test/a.ts"], ["web_backend/src/"]), "docs change"


def test_committed_conflict_markers_are_refused(tmp_path):
    repo = str(tmp_path / "tr-conflict")

    def sh(script):
        subprocess.run(["sh", "-c", script], cwd=repo, check=True, capture_output=True)

    (tmp_path / "tr-conflict").mkdir()
    sh('git init -q && git config user.email t@t && git config user.name t && printf "a\\n=======\\nb\\n" > ok.md && git add . && git commit -qm one')
    assert conflict_marker_problems(repo) == [], "a plain ======= line was refused"
    sh('printf "<<<<<<< HEAD\\nx\\n=======\\ny\\n>>>>>>> main\\n" > bad.md && git add . && git commit -qm two')
    problems = conflict_marker_problems(repo)
    assert problems != [] and "bad.md:1" in problems[0], "markers not found"
