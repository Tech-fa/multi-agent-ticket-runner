"""Ports of the tests/run.php tests that cover src/resources.php."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time

import pytest
from _core_fixtures import project_storage  # noqa: F401

from ticket_runner.db import fetch_value, memory_db
from ticket_runner.services.agent import agent_shell, ticket_worktree_path
from ticket_runner.services.projects import create_project, save_project_document
from ticket_runner.services.resources import (
    cleanup_ticket_resources,
    ensure_ticket_tmp_dir,
    process_table,
    register_ticket_resource,
    run_ticket_cleanup_commands,
    sweep_ticket_resources,
    ticket_tmp_dir,
)
from ticket_runner.services.tickets import claim_next_ticket, create_todo_ticket, report_ticket
from ticket_runner.services.watchdog import pid_alive, stop_process


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "data/agents").mkdir(parents=True)
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(root))
    for name in ("RUNNER_PID_PATH", "UNSTICK_PID_PATH", "TICKET_RUNNER_SERVER_PID"):
        monkeypatch.delenv(name, raising=False)
    return root


def _background(shell: str) -> int:
    """shell_exec('... & echo $!'): the process is left running, detached from this one."""
    out = subprocess.run(["sh", "-c", shell], capture_output=True, text=True).stdout
    return int(out.strip())


def test_cleanup_stops_only_what_the_ticket_agent_left_running(tmp_path, monkeypatch):
    root = tmp_path / "tr-test"
    monkeypatch.setenv("TICKET_TMP_ROOT", str(root))
    repo = "/nonexistent/shop-" + str(os.getpid())
    pids: list[int] = []

    # `; :` keeps sh alive so its command line (with $0) stays visible, like a browser with its profile path.
    def spawn(named: str) -> int:
        pid = _background("sh -c " + shlex.quote("sleep 60; :") + " " + shlex.quote(named) + " > /dev/null 2>&1 & echo $!")
        pids.append(pid)
        return pid

    try:
        db = memory_db()
        project = int(create_project(db, "Shop", "", "main", "", "QR")["id"])
        db.execute("UPDATE projects SET directory = :dir WHERE id = :id", {"dir": repo, "id": project})
        create_todo_ticket(db, "Opens browsers", "", "QR", project)
        worktree = ticket_worktree_path(repo, "QR-1")

        # Running before the ticket started, in the same worktree: a person's own process.
        before = spawn(worktree + "/server.js")
        plain = _background("sleep 61 > /dev/null 2>&1 & echo $!")
        pids.append(plain)
        time.sleep(1.2)

        claim_next_ticket(db)
        tmp = ensure_ticket_tmp_dir("QR-1")
        shell = agent_shell({"repo_path": "/r", "log_path": "/l", "tmp_dir": tmp, "agent_bin": "agent", "app_root": "/a",
                             "php_binary": "php", "base_branch": "main", "skill_path": "/s"},
                            {"ticket_key": "QR-1", "summary": "s", "description": ""})
        assert "TMPDIR=" + shlex.quote(tmp) in shell, "the agent does not get its own TMPDIR"

        browser = spawn("--user-data-dir=" + tmp + "/chrome-profile")
        server = spawn(worktree + "/node_modules/.bin/vite")
        other = spawn("--user-data-dir=" + ticket_tmp_dir("QR-10") + "/chrome")
        registered = _background("sleep 62 > /dev/null 2>&1 & echo $!")
        pids.append(registered)
        time.sleep(0.3)

        register_ticket_resource(db, "QR-1", registered, "chrome for e2e")
        with pytest.raises(ValueError):
            register_ticket_resource(db, "QR-1", before, "not mine")

        assert sweep_ticket_resources(db) == "", "a ticket still in progress was cleaned"
        assert pid_alive(browser) and pid_alive(registered), "cleanup ran while the ticket was in progress"

        listed = sorted(item["pid"] for item in cleanup_ticket_resources(db, "QR-1", True))
        expect = sorted([browser, server, registered])
        assert listed == expect, f"dry run listed {listed}, expected {expect}"

        report_ticket(db, "QR-1", "need_help", [], "Which browser should the tests use?")
        line = sweep_ticket_resources(db)
        assert line == "cleaned QR-1 (3)", "cleanup line: " + line
        time.sleep(0.3)
        for what, pid in {"browser": browser, "worktree server": server, "registered": registered}.items():
            assert not pid_alive(pid), "the " + what + " process was left running"
        for what, pid in {"earlier process": before, "plain process": plain, "other ticket": other}.items():
            assert pid_alive(pid), "the " + what + " was stopped"
        assert not os.path.isdir(tmp), "the temp folder was left"
        assert fetch_value(db, "SELECT COUNT(*) FROM ticket_resources WHERE cleaned_at = ''") == 0, "the registration was not marked cleaned"
        assert sweep_ticket_resources(db) == "", "a second pass found more to clean"
    finally:
        for pid in pids:
            if pid > 0:
                stop_process(pid)


def test_ticket_cleanup_runs_the_declared_cleanup_command_once_per_run(tmp_path):
    db = memory_db()
    repo = tmp_path / "cleanup"
    repo.mkdir(mode=0o700)
    project = create_project(db, "Delta", str(repo), "main", "", "D")
    t = create_todo_ticket(db, "Thing", "x", "D", int(project["id"]))
    save_project_document(db, int(project["id"]), 0, "skill", "App", "Ticket cleanup command: `printf %s {key} >> dropped.txt`\n")
    run_ticket_cleanup_commands(db, t["ticket_key"])
    run_ticket_cleanup_commands(db, t["ticket_key"])
    assert (repo / "dropped.txt").read_text().strip() == t["ticket_key"], "cleanup did not run exactly once with the key"



@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc start times are Linux only")
def test_linux_start_times_follow_the_wall_clock_not_the_rounded_boot_time():
    """ps on Linux adds a process's age to a whole-second, drifting boot time: a process started just after a
    ticket's run could look older than the run. process_table reads /proc against a precise boot time instead."""
    import subprocess as sp

    before = time.time()
    child = sp.Popen(["sleep", "30"])
    try:
        started = process_table()[child.pid]["started"]
        assert int(before) <= started <= int(time.time()), (before, started)
    finally:
        child.kill()
        child.wait()
