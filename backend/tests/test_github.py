"""Ports of the tests/run.php tests that cover src/github.php."""

import sys

import pytest

from ticket_runner.db import memory_db
from ticket_runner.services.agent import agent_shell
from ticket_runner.services.github import (
    gh_extract_pr_url,
    gh_fail,
    gh_normalize_state,
    gh_parse_pr_url,
    gh_parse_remote,
    gh_pr_create_command,
    gh_pr_list_command,
    gh_pr_merge_command,
    gh_pr_urls_from_json,
    gh_run,
    gh_token,
    parse_ghpr_args,
)
from ticket_runner.services.review import review_once
from ticket_runner.services.tickets import create_todo_ticket, load_ticket


def test_github_remotes_pull_request_urls_and_gh_commands_parse():
    assert gh_parse_remote("https://github.com/org/repo.git") == ["org", "repo"], "https remote"
    assert gh_parse_remote("git@github.com:org/repo.git") == ["org", "repo"], "ssh remote"
    assert gh_parse_remote("https://x-access-token:abc@github.com/org/repo") == ["org", "repo"], "https remote with token"
    assert gh_parse_remote("https://bitbucket.org/org/repo.git") is None, "bitbucket remote rejected"
    assert gh_parse_pr_url("https://github.com/org/repo/pull/12") == ["org", "repo", 12], "pr url"
    assert gh_parse_pr_url("https://github.com/org/repo/pull/12/files") is None, "pr url with suffix rejected"
    assert gh_normalize_state("open") == "OPEN", "state was not uppercased"
    assert gh_extract_pr_url("created\nhttps://github.com/org/repo/pull/4\n") == "https://github.com/org/repo/pull/4", "url not extracted"
    assert gh_pr_urls_from_json('[{"url":"https://github.com/org/repo/pull/4"}]') == ["https://github.com/org/repo/pull/4"], "list json"
    create = gh_pr_create_command("gh", "main", "T-1", "T-1: fix", "", "/tmp/body.md")
    assert create == ["gh", "pr", "create", "--base", "main", "--head", "T-1", "--title", "T-1: fix", "--body-file", "/tmp/body.md"], "create command"
    assert gh_pr_list_command("gh", "main", "T-1")[1] == "pr" and "--json" in gh_pr_list_command("gh", "main", "T-1"), "list command"
    assert gh_pr_merge_command("gh", "https://github.com/org/repo/pull/4") == ["gh", "pr", "merge", "https://github.com/org/repo/pull/4", "--merge"], "merge command"
    args = parse_ghpr_args(["ghpr.php", "create", "--base", "main", "--title", "T", "--body", "B"])
    assert args["base"] == "main" and args["title"] == "T" and args["body"] == "B" and args["head"] == "", "create args"
    for bad in [
        ["ghpr.php", "create", "--title", "T", "--body", "B"],
        ["ghpr.php", "create", "--base", "main", "--title", "T"],
        ["ghpr.php", "create", "--base", "main", "--title", "T", "--body", "B", "--body-file", "f"],
        ["ghpr.php", "nope"],
        ["ghpr.php", "list"],
        ["ghpr.php", "body", "--body", "B"],
    ]:
        with pytest.raises(ValueError):
            parse_ghpr_args(bad)


def test_pull_request_checks_use_gh_token_and_leave_the_ticket_alone_when_it_is_missing(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert gh_token() == "", "an unset token was accepted"
    monkeypatch.setenv("GH_TOKEN", "   ")
    assert gh_token() == "", "a blank token was accepted"
    monkeypatch.setenv("GH_TOKEN", "ghp_bad\ntoken")
    assert gh_token() == "", "a token with a newline was accepted"
    monkeypatch.setenv("GH_TOKEN", "  ghp_exampletoken  ")
    assert gh_token() == "ghp_exampletoken", "token was not trimmed"

    monkeypatch.setenv("GH_TOKEN", "")
    blank = gh_run("", [sys.executable, "-c", "import os, sys; sys.stdout.write('unset' if 'GH_TOKEN' not in os.environ else 'set')"])
    assert blank["code"] == 0 and blank["stdout"] == "unset", "blank token was forwarded: " + blank["stdout"] + " " + blank["stderr"]

    monkeypatch.setenv("GH_TOKEN", "ghp_exampletoken")
    got = gh_run("", [sys.executable, "-c", "import os, sys; sys.stdout.write(os.environ.get('GH_TOKEN', ''))"])
    assert got["code"] == 0 and got["stdout"] == "ghp_exampletoken", "token was not passed to gh"
    with pytest.raises(RuntimeError) as e:
        gh_fail({"code": 1, "stdout": "", "stderr": "denied ghp_exampletoken"}, "Could not read the pull request")
    assert "Could not read the pull request" in str(e.value), "error lost its reason"
    assert "ghp_exampletoken" not in str(e.value), "token leaked in the error"

    db = memory_db()
    create_todo_ticket(db, "Feature", "")
    db.execute("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/4', review_epoch = '2026-11-27T12:00:00+00:00' WHERE ticket_key = 'T-1'")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("REPO_PATH", raising=False)
    missing = review_once(db)
    assert missing == "T-1 unreadable", "missing token was not reported: " + missing
    assert load_ticket(db, "T-1")["status"] == "in_review", "a missing token changed the ticket"

    monkeypatch.setenv("GH_TOKEN", "ghp_exampletoken")
    shell = agent_shell({
        "agent_bin": "agent",
        "php_binary": "/usr/local/bin/php",
        "app_root": "/home/user/ticket-runner",
        "repo_path": "/home/user/repo",
        "base_branch": "main",
        "skill_path": "/home/user/ticket-runner/docs/skill.md",
        "log_path": "/home/user/ticket-runner/data/agent.log",
        "project_skill": "",
    }, {"ticket_key": "T-1", "summary": "s", "description": "", "help_note": ""})
    assert "env -u GH_TOKEN" in shell, "agent shell still receives GH_TOKEN"
    assert "ghp_exampletoken" not in shell, "token was written into the agent command"
