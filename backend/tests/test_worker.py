"""The background worker (ticket_runner/worker.py). Replaces the tests/run.php process-model tests:

- "start runs the checker and stop ends it"
- "the checker and the stuck-ticket check stop when the web server stops"
- "a new web server turns every project off and stops agents left from before"

The worker runs in a thread (run_worker with a stop event and a tiny interval) or, for signals, as a real
`python -m ticket_runner.cli worker` process. Every path is in a temp folder. No real agent, gh or network.
"""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from _core_fixtures import project_storage, row  # noqa: F401

from ticket_runner.db import open_database
from ticket_runner.services.drafts import list_drafts
from ticket_runner.services.projects import active_project_ids, create_project, project_by_id, project_runner_state
from ticket_runner.services.runner import (
    reconcile_runner,
    runner_alive,
    runner_beat_path,
    runner_pid_path,
    start_project,
    stop_project,
    ticket_agent_file,
)
from ticket_runner.services.tickets import claim_next_ticket, create_todo_ticket, report_ticket
from ticket_runner.services.watchdog import pid_alive, process_tree, stop_process
from ticket_runner.worker import run_worker


@pytest.fixture
def paths(tmp_path, monkeypatch, app_root_in_tmp):
    values = {
        "SQLITE_PATH": str(tmp_path / "db.sqlite"),
        "RUNNER_PID_PATH": str(tmp_path / "run" / "runner.pid"),
        "RUNNER_BEAT_PATH": str(tmp_path / "run" / "runner.beat"),
        "TICKET_TMP_ROOT": str(tmp_path / "t"),
        "AGENT_BIN": str(tmp_path / "fake-agent"),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    agent = tmp_path / "fake-agent"
    # Like a real agent running tests: it starts a child and waits.
    agent.write_text("#!/bin/sh\nsleep 63 &\nwait\n")
    agent.chmod(0o700)
    return values


class Running:
    """run_worker in a thread, with its output captured."""

    def __init__(self, interval: float = 0.05, unstick: float = 0.1) -> None:
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.code: int | None = None
        self.thread = threading.Thread(target=self._run, args=(interval, unstick), daemon=True)

    def _run(self, interval: float, unstick: float) -> None:
        self.code = run_worker(self.stop, self.out, self.err, interval, unstick, ready=self.ready.set)
        self.ready.set()

    def __enter__(self) -> "Running":
        self.thread.start()
        assert self.ready.wait(10), "the worker did not start"
        return self

    def __exit__(self, *exc) -> None:
        self.stop.set()
        self.thread.join(10)

    def wait_for(self, text: str, seconds: float = 10) -> str:
        deadline = time.time() + seconds
        while time.time() < deadline:
            if text in self.out.getvalue():
                return self.out.getvalue()
            time.sleep(0.02)
        raise AssertionError(f"worker never printed {text!r}: {self.out.getvalue()} {self.err.getvalue()}")


def _background(shell: str) -> int:
    return int(subprocess.run(["sh", "-c", shell], capture_output=True, text=True).stdout.strip())


def test_start_runs_the_worker_and_stop_ends_it(paths):
    db = open_database()
    project = int(create_project(db, "Loop", "", "main", "", "L")["id"])
    # A runner failure waiting in need_help: the unstick duty sends it back.
    create_todo_ticket(db, "Died on start", "", "L", project)
    claim_next_ticket(db)
    report_ticket(db, "L-1", "need_help", [], "Cursor agent did not start: boom")
    start_project(db, project)
    with pytest.raises(RuntimeError, match="The worker is not running"):
        reconcile_runner(db)  # a started project with no worker is reported on the board

    with Running() as worker:
        assert worker.code is None, "the worker ended at start: " + worker.err.getvalue()
        assert Path(runner_pid_path()).read_text().strip() == str(os.getpid()), "the worker did not record its pid"
        assert Path(runner_beat_path()).is_file() and runner_alive(), "the worker is not beating"
        assert active_project_ids(db) == [], "a project started before the worker stayed on"
        worker.wait_for("unstick: sent back L-1")
        assert row(db, "L-1")["status"] == "todo", "the unstick duty did not send the runner failure back"
        assert "nothing to run" not in worker.out.getvalue(), "the worker ran with every project off"

        db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'L-1'")
        start_project(db, project)
        reconcile_runner(db)  # the worker is alive: nothing to report
        worker.wait_for("nothing to run")
        stop_project(db, project)
        assert project_runner_state(project_by_id(db, project)) == 0, "stop did not turn the idle project off"
        time.sleep(0.15)  # a tick that began before the stop may still print
        lines = worker.out.getvalue().count("nothing to run")
        time.sleep(0.3)
        assert worker.out.getvalue().count("nothing to run") == lines, "the worker kept running a stopped project"
    assert worker.code == 0, "the worker did not exit cleanly: " + worker.err.getvalue()
    assert not Path(runner_pid_path()).exists(), "the pid file was left behind"
    assert not runner_alive(), "a stopped worker still reads as alive"
    db.close()


def test_a_new_worker_turns_every_project_off_and_stops_agents_left_from_before(paths):
    db = open_database()
    project = int(create_project(db, "Session", "", "main", "", "S")["id"])
    start_project(db, project)
    create_todo_ticket(db, "Running", "", "S", project)
    claim_next_ticket(db)
    agent = _background(f"'{paths['AGENT_BIN']}' > /dev/null 2>&1 & echo $!")
    Path(ticket_agent_file("S-1", "pid")).write_text(str(agent))
    db.execute(
        "INSERT INTO drafts (project_id, requirement_ids, note, status, pid, created_at, updated_at) "
        "VALUES (:p, 'FR-1', '', 'running', :pid, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
        {"p": project, "pid": 0},
    )
    try:
        time.sleep(0.2)
        tree = process_tree(agent)
        assert len(tree) >= 2, "fake agent did not start its child"
        with Running() as worker:
            assert active_project_ids(db) == [], "a project was still running after the worker started"
            assert [p for p in tree if pid_alive(p)] == [], "the agent or its child was still running"
            saved = row(db, "S-1")
            assert saved["status"] == "todo", "the running ticket was not returned to to-do"
            assert "Stopped because the app was restarted." in str(saved["help_note"]), "restart note missing"
            assert [d["status"] for d in list_drafts(db, project)] == ["queued"], "the running draft was not requeued"
            assert "S-1 stopped, 1 draft requeued" in worker.out.getvalue(), worker.out.getvalue()

            # Later ticks of the same worker leave a started project alone.
            db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'S-1'")
            db.execute("DELETE FROM drafts")
            start_project(db, project)
            worker.wait_for("nothing to run")
            assert active_project_ids(db) == [project], "a project started on this worker was turned off"
    finally:
        stop_process(agent)
    db.close()


def test_a_second_worker_refuses_to_start(paths):
    with Running():
        out, err = io.StringIO(), io.StringIO()
        code = run_worker(threading.Event(), out, err, 0.05, 0.1)
        assert code == 1 and "Another worker is running (pid " + str(os.getpid()) + ")." in err.getvalue(), err.getvalue()
        assert Path(runner_pid_path()).read_text().strip() == str(os.getpid()), "the refused worker touched the pid file"


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_the_worker_process_exits_cleanly_on_a_signal(paths, signum, tmp_path):
    db = open_database()
    project = int(create_project(db, "Signal", "", "main", "", "G")["id"])
    db.close()
    env = dict(os.environ, RUNNER_INTERVAL_SECONDS="1", UNSTICK_INTERVAL_SECONDS="1", PYTHONUNBUFFERED="1")
    log = tmp_path / "worker.log"
    with open(log, "w") as fh:
        proc = subprocess.Popen([sys.executable, "-m", "ticket_runner.cli", "worker"], env=env, stdout=fh, stderr=subprocess.STDOUT,
                                cwd=str(tmp_path))
    try:
        deadline = time.time() + 15
        while time.time() < deadline and "started:" not in log.read_text():
            time.sleep(0.05)
        assert "started:" in log.read_text(), "the worker did not start: " + log.read_text()
        assert Path(runner_pid_path()).read_text().strip() == str(proc.pid), "the worker did not record its pid"
        db = open_database()
        start_project(db, project)
        db.close()
        while time.time() < deadline and "nothing to run" not in log.read_text():
            time.sleep(0.05)
        assert "nothing to run" in log.read_text(), "the worker did not tick a started project: " + log.read_text()
        assert runner_alive(), "the worker process is not beating"
        proc.send_signal(signum)
        assert proc.wait(10) == 0, "the worker did not exit cleanly: " + log.read_text()
        assert "worker stopped: no agents running" in log.read_text(), log.read_text()
        assert not Path(runner_pid_path()).exists(), "the pid file was left behind"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
