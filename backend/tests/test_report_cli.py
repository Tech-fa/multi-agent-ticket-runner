"""Ports of the tests/run.php tests that run bin/report.php, against report_cli.report_main."""

from __future__ import annotations

import shlex
import subprocess
import sys

import pytest

from ticket_runner.db import fetch_one, open_database
from ticket_runner.report_cli import report_main
from ticket_runner.services.tickets import claim_next_ticket, create_todo_ticket

PY = shlex.quote(sys.executable)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """The app root is a temp folder: no .env is loaded and agent logs stay out of the checkout."""
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(root))
    monkeypatch.setenv("SKIP_PR_VERIFY", "1")
    monkeypatch.delenv("TEST_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("BASE_BRANCH", raising=False)


def _run(capsys, argv: list[str]) -> dict:
    code = report_main(argv)
    out = capsys.readouterr()
    return {"code": code, "out": out.out + out.err}


def test_report_php_runs_the_test_command_and_stores_the_capture(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "tickets.sqlite"
    repo = tmp_path / "repo"
    repo.mkdir()
    ok = tmp_path / "ok.py"
    bad = tmp_path / "bad.py"
    ok.write_text('import sys\nsys.stdout.write("captured-ok\\n")\n')
    bad.write_text('import sys\nsys.stdout.write("captured-fail\\n")\nsys.exit(2)\n')
    db = open_database(str(db_path))
    create_todo_ticket(db, "Show evidence", "")
    claim_next_ticket(db)
    monkeypatch.setenv("PROJECT_SKILL_PATH", "none")
    monkeypatch.setenv("REPO_PATH", str(repo))
    monkeypatch.setenv("SQLITE_PATH", str(db_path))

    def run(script) -> dict:
        return _run(capsys, ["report.php", "--key", "T-1", "--status", "done", "--pr", "https://github.com/org/repo/pull/1",
                             "--test-cmd", PY + " " + shlex.quote(str(script))])

    fail = run(bad)
    assert fail["code"] != 0, "failing tests were accepted: " + fail["out"]
    mid = fetch_one(db, "SELECT status, evidence FROM tickets WHERE ticket_key = 'T-1'")
    assert mid["status"] == "in_progress" and mid["evidence"] == "", "failed run changed the row"

    passed = run(ok)
    assert passed["code"] == 0 and "T-1 in_review" in passed["out"], "review was not stored: " + passed["out"]
    saved = fetch_one(db, "SELECT status, pr_urls, evidence FROM tickets WHERE ticket_key = 'T-1'")
    assert saved["status"] == "in_review", "status " + saved["status"]
    assert saved["pr_urls"] == "https://github.com/org/repo/pull/1", "pr was not stored"
    assert "Result: exit 0" in saved["evidence"], "exit line missing"
    assert "captured-ok" in saved["evidence"], "captured output missing"
    assert "Captured:" in saved["evidence"], "capture time missing"


def test_report_php_refuses_done_until_the_branch_updates_the_project_skill(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "skill"
    repo.mkdir(mode=0o700)
    db_path = tmp_path / "skill.sqlite"

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                       capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / "ok.py").write_text('print("fine")\n')
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "T-1")
    (repo / "feature.py").write_text("\n")
    git("add", "-A")
    git("commit", "-q", "-m", "feature")
    db = open_database(str(db_path))
    create_todo_ticket(db, "Feature", "")
    claim_next_ticket(db)
    monkeypatch.setenv("BASE_BRANCH", "main")
    monkeypatch.setenv("PROJECT_SKILL_PATH", ".cursor/skills/internal-audit-agent/SKILL.md")
    monkeypatch.setenv("REPO_PATH", str(repo))
    monkeypatch.setenv("SQLITE_PATH", str(db_path))

    def report() -> dict:
        return _run(capsys, ["report.php", "--key", "T-1", "--status", "done", "--pr", "https://github.com/o/r/pull/1",
                             "--test-cmd", PY + " ok.py"])

    first = report()
    assert first["code"] != 0 and "does not update" in first["out"], "done accepted without a skill change: " + first["out"]
    assert fetch_one(db, "SELECT status FROM tickets WHERE ticket_key = 'T-1'")["status"] == "in_progress", "refused report changed the row"
    (repo / ".cursor/skills/internal-audit-agent").mkdir(parents=True, mode=0o700)
    (repo / ".cursor/skills/internal-audit-agent/SKILL.md").write_text("skill\n")
    git("add", "-A")
    git("commit", "-q", "-m", "skill")
    second = report()
    assert second["code"] == 0 and "T-1 in_review" in second["out"], "review refused after the skill change: " + second["out"]
