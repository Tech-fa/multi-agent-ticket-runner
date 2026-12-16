"""Ports of the tests/run.php tests that cover src/runner.php (the ticket flow, the watch and the chat).

The process-model tests (loop, unstick, web server session) are replaced by tests/test_worker.py.
No real agent, gh or network: agents are small shell scripts named by AGENT_BIN.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from _core_fixtures import project_storage, raises_value_error, row, sample_evidence  # noqa: F401

from ticket_runner.db import fetch_value, memory_db
from ticket_runner.services.agent import agent_command, bug_prompt_block, path_belongs_to_ticket
from ticket_runner.services.drafts import draft_once
from ticket_runner.services.projects import (
    active_project_ids,
    create_project,
    project_by_id,
    project_runner_on,
    project_runner_state,
    project_runner_stopping,
    running_project_ids,
    set_project_parallel,
    set_project_runner,
)
from ticket_runner.services.review import review_once
from ticket_runner.services.runner import (
    bug_reference,
    release_runner_blocks,
    runner_fault_note,
    runner_recovery_action,
    run_ticket_once,
    settle_stopping_projects,
    stop_project,
    ticket_agent_file,
    ticket_chat_entries,
    watch_once,
)
from ticket_runner.services.tickets import (
    claim_next_ticket,
    create_todo_ticket,
    load_ticket,
    report_ticket,
    return_quiet_ticket,
    save_ticket_edit,
    stop_running_ticket,
    ticket_max_minutes,
)
from ticket_runner.services.watchdog import agent_check, pid_alive, process_tree, stop_process


def _gmdate(ts: float) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def _background(shell: str) -> int:
    """shell_exec('... & echo $!'): the process is left running, detached from this one (no zombie)."""
    return int(subprocess.run(["sh", "-c", shell], capture_output=True, text=True).stdout.strip())


def _fake_agent(directory: Path, sleep: int) -> Path:
    """An agent that starts a child and waits, like a real one running tests."""
    script = directory / "fake-agent"
    script.write_text(f"#!/bin/sh\nsleep {sleep} &\nwait\n")
    script.chmod(0o700)
    return script


def git(repo, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(done.stdout + done.stderr)
    return done.stdout


def _repo(repo: Path, branch: str | None = None) -> None:
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "README").write_text("base\n")
    git(repo, "add", "README")
    git(repo, "commit", "-m", "base")
    if branch is not None:
        git(repo, "checkout", "-b", branch)


def test_started_projects_run_only_their_own_tickets(monkeypatch):
    # The run_ticket_once, review_once and draft_once parts. The claim parts are in test_tickets.py.
    monkeypatch.setenv("AGENT_BIN", "/nonexistent/agent")
    db = memory_db()
    alpha_id = int(create_project(db, "Alpha", "", "main", "", "A")["id"])
    beta_id = int(create_project(db, "Beta", "", "main", "", "B")["id"])
    create_todo_ticket(db, "Alpha work", "", "A", alpha_id)
    create_todo_ticket(db, "Beta work", "", "B", beta_id)
    db.execute("UPDATE tickets SET created_at = '2019-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'")

    assert run_ticket_once(db, []) == "nothing to run", "a stopped runner claimed work"
    assert row(db, "A-1")["status"] == "todo" and row(db, "B-2")["status"] == "todo", "a stopped run changed a ticket"

    db.execute("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/1', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'A-1'")
    db.execute("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/2', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'")
    set_project_runner(db, alpha_id, True)
    approved = lambda url, *rest: {"state": "OPEN", "review_decision": "APPROVED", "comments": []}  # noqa: E731
    line = review_once(db, approved, running_project_ids(db))
    assert line == "A-1 done", "review ran the wrong project: " + line
    assert row(db, "A-1")["status"] == "done", "the started project was not reviewed"
    assert row(db, "B-2")["status"] == "in_review", "the stopped project was reviewed"

    now = _gmdate(time.time())
    for project in (alpha_id, beta_id):
        db.execute(
            "INSERT INTO drafts (project_id, requirement_ids, note, status, created_at, updated_at) "
            "VALUES (:project, 'FR-1', '', 'queued', :now, :now)",
            {"project": project, "now": now},
        )
    draft_line = draft_once(db, running_project_ids(db))
    assert "failed" in draft_line, "the started draft was not attempted: " + draft_line
    status = "SELECT status FROM drafts WHERE project_id = :project"
    assert fetch_value(db, status, {"project": alpha_id}) == "failed", "the started project draft stayed queued"
    assert fetch_value(db, status, {"project": beta_id}) == "queued", "the stopped project draft was started"


def test_stop_lets_the_ticket_in_progress_finish_and_claims_nothing_further():
    db = memory_db()
    alpha_id = int(create_project(db, "Alpha", "", "main", "", "A")["id"])
    beta_id = int(create_project(db, "Beta", "", "main", "", "B")["id"])
    set_project_runner(db, alpha_id, True)
    set_project_runner(db, beta_id, True)
    create_todo_ticket(db, "Alpha running", "", "A", alpha_id)
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'A-1'")
    create_todo_ticket(db, "Alpha next", "", "A", alpha_id)
    create_todo_ticket(db, "Beta waiting", "", "B", beta_id)

    stop_project(db, alpha_id)
    alpha = project_by_id(db, alpha_id)
    assert alpha is not None and project_runner_stopping(alpha), "a busy project did not stay up to finish"
    assert running_project_ids(db) == [beta_id], "a stopping project was still eligible: " + json.dumps(running_project_ids(db))
    assert active_project_ids(db) == [alpha_id, beta_id], "the finishing project left the checker"
    during = claim_next_ticket(db, running_project_ids(db))
    assert during is not None and during["ticket_key"] == "B-3", "the other project did not run while this one finishes"
    assert row(db, "A-2")["status"] == "todo", "the stopping project was claimed"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-3'")

    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'A-1'")
    settle_stopping_projects(db)
    alpha = project_by_id(db, alpha_id)
    assert alpha is not None and project_runner_state(alpha) == 0, "the project stayed stopping after its ticket finished"
    claimed = claim_next_ticket(db, running_project_ids(db))
    assert claimed is not None and claimed["ticket_key"] == "B-3", "the running project was not claimed: " + json.dumps(claimed)
    assert row(db, "A-2")["status"] == "todo", "the stopped project was claimed"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-3'")

    stop_project(db, beta_id)
    beta = project_by_id(db, beta_id)
    assert beta is not None and project_runner_state(beta) == 0, "an idle project was not stopped"
    assert active_project_ids(db) == [], "a stopped project stayed active"

    set_project_runner(db, alpha_id, True)
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'A-2'")
    stop_project(db, alpha_id)
    set_project_runner(db, alpha_id, True)
    alpha = project_by_id(db, alpha_id)
    assert alpha is not None and project_runner_on(alpha), "start did not cancel stopping"
    assert raises_value_error(stop_project, db, 99999) == "That project does not exist.", "an unknown project was stopped"


def test_a_project_runs_several_independent_tickets_up_to_its_limit(tmp_path, monkeypatch):
    # The runner part: run_ticket_once starts an agent for each free slot, in its own worktree.
    agent = _fake_agent(tmp_path, 60)
    monkeypatch.setenv("AGENT_BIN", str(agent))
    monkeypatch.setenv("TICKET_TMP_ROOT", str(tmp_path / "t"))
    repo = tmp_path / "shop"
    _repo(repo)
    db = memory_db()
    id = int(create_project(db, "Shop", str(repo), "main", "", "S")["id"])
    set_project_parallel(db, id, "2")
    create_todo_ticket(db, "First", "", "S", id)
    create_todo_ticket(db, "Needs the first", "", "S", id)
    create_todo_ticket(db, "Independent", "", "S", id)
    db.execute("UPDATE tickets SET depends_on = 'S-1' WHERE ticket_key = 'S-2'")
    pids: list[int] = []
    try:
        line = run_ticket_once(db, [id])
        for key in ("S-1", "S-3"):
            path = Path(ticket_agent_file(key, "pid"))
            if path.is_file():
                pids.append(int(path.read_text().strip()))
        assert line == "started S-1; started S-3", "the runner did not fill the free slots: " + line
        assert row(db, "S-1")["status"] == "in_progress" and row(db, "S-3")["status"] == "in_progress", "a started ticket is not in progress"
        assert row(db, "S-2")["status"] == "todo", "the dependent ticket was claimed"
        assert len(pids) == 2 and all(pid_alive(p) for p in pids), "the agents are not running"
        log = Path(ticket_agent_file("S-1", "log")).read_text()
        assert "S-1 started" in log, "the start was not written to the agent log"
        assert (Path(ticket_agent_file("S-1", "log")).parent / "S-1.pid").is_file(), "the pid file is missing"
        assert git(repo, "worktree", "list").count("\n") == 3, "each ticket did not get its own worktree"
        assert watch_once(db) == "S-1 ok, S-3 ok", "a fresh running agent was flagged"
        assert run_ticket_once(db, [id]) == "S-1 ok, S-3 ok", "a ticket ran past the limit"
    finally:
        for pid in pids:
            stop_process(pid)


def test_the_checker_sends_its_own_failures_back_to_to_do_once():
    db = memory_db()
    create_todo_ticket(db, "Died on start", "")
    claim_next_ticket(db)
    report_ticket(db, "T-1", "need_help", [], "Cursor agent exited without reporting. No agent log was written.")
    create_todo_ticket(db, "Needs a person", "")
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'T-2'")
    report_ticket(db, "T-2", "need_help", [], "Which service owns this setting?")
    line = release_runner_blocks(db)
    assert line == "sent back T-1", "the runner failure was not sent back: " + line
    assert row(db, "T-1")["status"] == "todo", "the runner failure stayed blocked"
    note = row(db, "T-1")["help_note"]
    assert "Sent back by the checker" in note and "Do not start the ticket over" in note, "the return instruction is missing"
    assert row(db, "T-2")["status"] == "need_help", "a question was sent back"
    db.execute("UPDATE tickets SET status = 'need_help' WHERE ticket_key = 'T-1'")
    assert release_runner_blocks(db) == "", "the same ticket was sent back twice"
    assert row(db, "T-1")["status"] == "need_help", "a second return changed the ticket"


def test_a_silent_agent_is_stopped_and_its_ticket_goes_back_to_to_do_then_blocks_after_the_retries(tmp_path, monkeypatch):
    agent = _fake_agent(tmp_path, 61)
    monkeypatch.setenv("AGENT_BIN", str(agent))
    monkeypatch.setenv("AGENT_QUIET_RETRIES", "1")
    key = "QZ-1"
    agents: list[int] = []

    def start(db) -> int:
        claimed = claim_next_ticket(db)
        assert claimed is not None and claimed["ticket_key"] == key, "the ticket was not claimed"
        db.execute("UPDATE tickets SET updated_at = :old WHERE ticket_key = :key", {"old": _gmdate(time.time() - 600), "key": key})
        pid = _background(f"'{agent}' > /dev/null 2>&1 & echo $!")
        agents.append(pid)
        Path(ticket_agent_file(key, "pid")).write_text(str(pid))
        log = Path(ticket_agent_file(key, "log"))
        log.write_text("running the tests\n")
        old = time.time() - 400
        os.utime(log, (old, old))
        time.sleep(0.2)
        return pid

    try:
        db = memory_db()
        create_todo_ticket(db, "Goes quiet", "", "QZ")
        db.execute("UPDATE tickets SET help_note = 'Earlier question.\n\nAnswer: use the v2 API.' WHERE ticket_key = 'QZ-1'")

        pid = start(db)
        line = watch_once(db)
        assert line == "QZ-1 sent back (quiet)", "the silent agent was not sent back: " + line
        assert not pid_alive(pid), "the silent agent was left running"
        saved = row(db, key)
        assert saved["status"] == "todo", "the ticket did not go back to to-do"
        assert int(saved["quiet_returns"]) == 1, "the return was not counted"
        assert "Answer: use the v2 API." in saved["help_note"], "the earlier answer was lost"
        assert "Stopped by the checker" in saved["help_note"] and "Do not start the ticket over" in saved["help_note"], "the return note is missing"
        assert not runner_fault_note(saved["help_note"]), "the return note reads as a runner fault"

        # Past the retries, the next silent stop blocks the ticket.
        pid = start(db)
        assert watch_once(db) == "QZ-1 need_help", "a ticket past its retries was not blocked"
        assert not pid_alive(pid), "the second silent agent was left running"
        saved = row(db, key)
        assert saved["status"] == "need_help", "the ticket was not blocked"
        assert "stopped 2 times" in saved["help_note"], "the block note is missing: " + saved["help_note"]
        assert release_runner_blocks(db) == "", "the checker sent a repeatedly silent ticket back"

        # Reaching review starts the count again.
        db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'QZ-1'")
        report_ticket(db, key, "done", ["https://github.com/o/r/pull/1"], "", sample_evidence())
        assert int(row(db, key)["quiet_returns"]) == 0, "review did not reset the count"
    finally:
        for pid in agents:
            stop_process(pid)


def test_a_dead_agent_is_blocked_with_its_last_log_line(monkeypatch):
    # Not a run.php test on its own: the dead branch of watch_ticket, which the stuck-ticket check relies on.
    monkeypatch.setenv("AGENT_BIN", "/nonexistent/fake-agent")
    db = memory_db()
    create_todo_ticket(db, "Dies", "")
    claim_next_ticket(db)
    db.execute("UPDATE tickets SET updated_at = :old WHERE ticket_key = 'T-1'", {"old": _gmdate(time.time() - 600)})
    Path(ticket_agent_file("T-1", "log")).write_text("Error: out of memory\n")
    assert watch_once(db) == "T-1 need_help", "a dead agent was left in progress"
    note = row(db, "T-1")["help_note"]
    assert note.startswith("Cursor agent exited without reporting. Last log:") and "out of memory" in note, note
    assert runner_fault_note(note), "a dead agent is not a runner fault"
    assert release_runner_blocks(db) == "sent back T-1", "the dead agent's ticket was not sent back"


def test_stopping_a_running_ticket_returns_it_to_to_do_and_keeps_the_note():
    db = memory_db()
    create_todo_ticket(db, "Running", "")
    claim_next_ticket(db)
    stop_running_ticket(db, "T-1")
    saved = row(db, "T-1")
    assert saved["status"] == "todo", "stopped ticket stayed running"
    assert "Stopped from the board." in str(saved["help_note"]), "stop note missing"
    assert raises_value_error(stop_running_ticket, db, "T-1") is not None, "a to-do ticket was stopped"
    assert "Stopped from the board." in Path(ticket_agent_file("T-1", "log")).read_text(), "the stop was not written to the chat"


def test_a_stopped_ticket_passes_its_chat_to_the_next_agent():
    key = "T-chat-resume"
    Path(ticket_agent_file(key, "log")).write_text("\n".join([
        "[2026-01-01T00:00:00Z] T-chat-resume started",
        '{"type":"user","message":{"content":[{"type":"text","text":"Work ticket T-chat-resume. SECRET_PRIOR_PROMPT"}]}}',
        '{"type":"assistant","message":{"content":[{"type":"text","text":"I edited queue.php."}]}}',
        '{"type":"tool_call","tool_call":{"shellToolCall":{"args":{"command":"php tests/run.php"}}}}',
        "Stopped from the board.",
    ]) + "\n")
    config = {
        "cli_command": "/home/user/ticket-runner/backend/.venv/bin/ticket-runner",
        "app_root": "/home/user/ticket-runner",
        "base_branch": "main",
        "skill_path": "/home/user/ticket-runner/docs/skill.md",
        "agent_bin": "agent",
        "repo_path": "/tmp/repo",
    }
    text = "\n".join(agent_command(config, {"ticket_key": key, "summary": "Keep the queue", "description": "",
                                            "help_note": "Stopped from the board."}))
    assert "Earlier conversation for this ticket" in text, "chat was not added to the prompt"
    assert "Do not start the ticket over" in text, "continue instruction missing"
    assert "I edited queue.php." in text, "agent message missing from the prompt"
    assert "php tests/run.php" in text, "tool call missing from the prompt"
    assert "Stopped from the board." in text, "stop line missing from the prompt"
    assert "SECRET_PRIOR_PROMPT" not in text, "the previous prompt was nested into the next one"
    fresh = "\n".join(agent_command(config, {"ticket_key": "T-chat-none", "summary": "s", "description": "", "help_note": ""}))
    assert "Earlier conversation" not in fresh, "a ticket with no log was given a chat"


def test_a_ticket_log_becomes_a_chat_including_plain_text_and_stream_json():
    raw = (
        "[2026-01-01T00:00:00Z] T-1 started\n"
        '{"type":"assistant","message":{"content":[{"type":"text","text":"Looking at the queue."}]}}\n'
        '{"type":"tool_call","tool_call":{"shellToolCall":{"args":{"command":"php tests/run.php"}}}}\n'
        '{"type":"result","result":"Done."}\n'
        "Stopped from the board.\n"
    )
    entries = ticket_chat_entries(raw)
    assert len(entries) == 5, "entry count " + str(len(entries))
    assert entries[0]["role"] == "note" and "started" in entries[0]["text"], "start line missing"
    assert entries[1]["role"] == "agent" and entries[1]["text"] == "Looking at the queue.", "assistant text missing"
    assert entries[2]["role"] == "tool" and "php tests/run.php" in entries[2]["text"], "tool call missing"
    assert entries[3]["role"] == "agent" and entries[3]["text"] == "Done.", "result missing"
    assert entries[4]["role"] == "note" and "Stopped" in entries[4]["text"], "stop line missing"
    # Not in run.php: notes in a row join, a user line is "you", and only the latest 400 are kept.
    joined = ticket_chat_entries("one\r\ntwo\n" + '{"type":"user","message":"hi"}\n' + '{"type":"tool_call","toolCall":{"readToolCall":{"args":{"path":"a.php"}}}}')
    assert joined == [{"role": "note", "text": "one\ntwo"}, {"role": "you", "text": "hi"}, {"role": "tool", "text": "read a.php"}], joined
    many = ticket_chat_entries("\n".join('{"type":"result","result":"r' + str(i) + '"}' for i in range(450)))
    assert len(many) == 401 and many[0]["role"] == "note" and many[-1]["text"] == "r449", "the chat was not cut to the latest 400"


def test_a_dirty_checkout_commits_ticket_work_and_stashes_the_rest(tmp_path):
    # The release_runner_blocks half. path_belongs_to_ticket and the repair itself are in test_agent.py.
    summary = "Git and guard: preflight, platform and pack guard rules"
    assert path_belongs_to_ticket("WI-3016", summary, "docs/verification/WI-3016.md", []), "the ticket key was rejected"
    repo = tmp_path / "dirty"
    _repo(repo, "WI-3016")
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
    db.execute("UPDATE tickets SET status = 'need_help', checker_returns = 1, help_note = 'Cursor agent did not start: The project directory is on WI-3016 and has uncommitted changes.' WHERE ticket_key = 'WI-1'")
    db.execute("UPDATE tickets SET ticket_key = 'WI-3016' WHERE ticket_key = 'WI-1'")
    line = release_runner_blocks(db)
    assert line == "sent back WI-3016", "the dirty checkout was not repaired: " + line
    saved = row(db, "WI-3016")
    assert saved["status"] == "todo", "the repaired ticket stayed blocked"
    assert "was committed" in str(saved["help_note"]) and "Do not start the ticket over" in str(saved["help_note"]), "continue instruction missing"
    assert git(repo, "status", "--porcelain").strip() == "", "the checkout was left dirty"
    assert "more" in (repo / "api/src/core/git/guard.ts").read_text(), "ticket work was not committed"
    assert not (repo / "docs/verification/WI-3014.md").is_file() and not (repo / "web/src/views/Panel.vue").is_file(), "unrelated files were left in the checkout"
    assert "changes not part of WI-3016" in git(repo, "stash", "list"), "unrelated changes were not stashed"

    (repo / "web/src/views").mkdir(parents=True, exist_ok=True)
    (repo / "web/src/views/Panel.vue").write_text("again\n")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Cursor agent did not start: The project directory is on WI-3016 and has uncommitted changes.' WHERE ticket_key = 'WI-3016'")
    assert release_runner_blocks(db) == "", "a third repair ran"
    assert (repo / "web/src/views/Panel.vue").is_file(), "the extra repair stashed a file"


def test_unrelated_dirty_changes_are_stashed_and_the_ticket_starts_over(tmp_path):
    # The release_runner_blocks half. The repair itself is in test_agent.py.
    repo = tmp_path / "stash"
    _repo(repo, "WI-9")
    git(repo, "commit", "--allow-empty", "-m", "WI-9: start")
    (repo / "web/src/views").mkdir(parents=True)
    (repo / "web/src/views/Panel.vue").write_text("view\n")
    db = memory_db()
    project = create_project(db, "Demo", str(repo), "main", "", "WI")
    create_todo_ticket(db, "Git and guard preflight", "", "WI", int(project["id"]))
    db.execute("UPDATE tickets SET ticket_key = 'WI-9', status = 'need_help', help_note = 'Cursor agent did not start: The project directory is on WI-9 and has uncommitted changes.' WHERE ticket_key = 'WI-1'")
    line = release_runner_blocks(db)
    assert line == "sent back WI-9", "unrelated changes were not cleared: " + line
    saved = row(db, "WI-9")
    assert saved["status"] == "todo" and "Start the ticket over" in str(saved["help_note"]), "start-over instruction missing"
    assert not (repo / "web/src/views/Panel.vue").is_file(), "the unrelated file stayed in the checkout"
    assert git(repo, "status", "--porcelain").strip() == "", "the checkout was left dirty"


def test_a_bug_can_reference_the_ticket_it_is_in():
    # The bug_reference half. The bug_of field is in test_tickets.py, the prompt block alone in test_agent.py.
    db = memory_db()
    orig = create_todo_ticket(db, "Add hazards", "Hazard register.")
    bug = create_todo_ticket(db, "Bug in hazards", "Saving fails.")
    save_ticket_edit(db, bug["ticket_key"], {"summary": "Bug in hazards", "description": "Saving fails.", "bug_of": orig["ticket_key"]})
    db.execute(
        "UPDATE tickets SET status = 'done', pr_urls = 'https://github.com/o/r/pull/7', evidence = 'Command: npm test\nResult: exit 0' WHERE ticket_key = :k",
        {"k": orig["ticket_key"]},
    )
    log = ticket_agent_file(orig["ticket_key"], "log")
    Path(log).write_text('{"type":"assistant","message":{"content":[{"type":"text","text":"Added HazardService and the /hazards page."}]}}\n')
    ref = bug_reference(db, orig["ticket_key"], None)
    assert ref is not None and ref["pr_urls"] == ["https://github.com/o/r/pull/7"], "pull requests"
    assert ref["last_words"] == ["Added HazardService and the /hazards page."], "last words"
    assert ref["log_path"] == log and ref["log_bytes"] == os.path.getsize(log) and ref["base"] == "main", "log or base"
    ticket = dict(load_ticket(db, bug["ticket_key"]), bug_ref=ref)
    block = bug_prompt_block(ticket)
    for needle in ("bug in ticket " + orig["ticket_key"], "gh pr diff", log, "HazardService", "exit 0"):
        assert needle in block, "prompt lacks " + needle
    assert bug_prompt_block({"bug_of": ""}) == "", "block for a normal ticket"
    assert "no longer on the board" in bug_prompt_block({"bug_of": "T-9", "bug_ref": None}), "missing ref"
    assert bug_reference(db, "T-404", None) is None, "missing ticket"


def test_a_ticket_can_set_its_own_run_limit(monkeypatch):
    # The agent_check lines. The field and its form are in test_tickets.py.
    monkeypatch.setenv("WATCHDOG_MAX_MINUTES", "45")
    assert agent_check(True, 100 * 60, 10, ticket_max_minutes({"max_minutes": 180})) == "ok", "own limit overran"
    assert agent_check(True, 100 * 60, 10, ticket_max_minutes({})) == "overrun", "default limit kept running"


def test_watchdog_flags_a_dead_process_and_an_overrun_leaves_healthy_ones():
    # The runner_recovery_action and runner_fault_note lines. The rest is in test_watchdog.py.
    assert runner_recovery_action(True, 10, True) == "none", "a fresh checker was restarted"
    assert runner_recovery_action(True, 300, True) == "restart", "a silent checker was left stuck"
    assert runner_recovery_action(True, None, True) == "restart", "a checker with no heartbeat was left stuck"
    assert runner_recovery_action(False, None, True) == "start", "a dead checker with work waiting was left down"
    assert runner_recovery_action(True, 300, False) == "stop", "a silent idle checker was restarted"
    assert runner_recovery_action(False, None, False) == "none", "an idle stopped checker was started"
    assert runner_fault_note("Cursor agent exited without reporting. No agent log was written."), "a missing log was left blocked"
    assert runner_fault_note("The agent start did not return."), "a hung start was left blocked"
    assert not runner_fault_note("Which service owns this setting?"), "a question was treated as a runner fault"
    assert not runner_fault_note("The pull request was closed without being merged."), "a closed pull request was treated as a runner fault"
    assert not runner_fault_note("No agent log was written.\n\nAnswer: Sent back by the checker."), "a ticket already sent back was eligible again"


def test_a_busy_cpu_counts_as_agent_activity():
    # The return_quiet_ticket line. The CPU sampling is in test_watchdog.py.
    db = memory_db()
    t = create_todo_ticket(db, "Long fix", "Fix the build.")
    db.execute("UPDATE tickets SET status = 'in_progress', queue_order = 0 WHERE ticket_key = :k", {"k": t["ticket_key"]})
    return_quiet_ticket(db, t["ticket_key"], "Stopped by the checker.")
    assert load_ticket(db, t["ticket_key"])["queue_order"] is not None, "a quiet return lost its queue place"
