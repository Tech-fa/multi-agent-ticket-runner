"""The background worker: one long-running process (`ticket-runner worker`), replacing bin/loop.php and
bin/unstick.php and the pid files a web request used to manage.

- On start it takes a session-level Postgres advisory lock on its own connection, so only one worker runs
  against a database (the lock goes away with the connection if the process dies). It writes its pid to
  runner_pid_path() (the resource cleanup never stops the app's own process) and a heartbeat to
  runner_beat_path().
- It then does what a new web server did in the PHP app (begin_server_session): every project is turned off
  and the agents a previous worker left running are stopped, their tickets back in to-do.
- Every RUNNER_INTERVAL_SECONDS (and once at start) it settles stopping projects and, when any project is
  started or still finishing, runs run_once over the started ones: drafts, the agent watch, the cleanup
  sweep, review and claiming. It also polls GitHub through the App (github_sync.poll_github), the fallback
  for missed webhooks; that step is skipped when the App is not configured. Then the jobs step: expired job
  leases go back to the queue and pull requests without CI are flagged (services/jobs.tick). Then it counts
  blocked tickets per project and emails owners when a project goes above five (services/email.tick_blocked_alerts).
  run_once only runs projects without a GitHub repository; a GitHub project's work is done by its members' agents.
- Every UNSTICK_INTERVAL_SECONDS (300, and once at start) it runs the unstick duties (recover_stuck_runner):
  the agent watch, the cleanup sweep and release_runner_blocks.
- SIGTERM or SIGINT ends it after the current step. Like the PHP loop when its app stopped, it stops the
  agents on the way out so nothing keeps working on the repos without the app, then removes its pid file.

Run it under a supervisor (systemd Restart=on-failure). A step that hangs is not interrupted here. When the
database connection is lost the worker exits with 1, and the supervisor starts it again.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Callable, TextIO

from .config import boot
from .db import Connection, open_database, try_session_lock
from .coerce import to_int, trim
from .services.projects import active_project_ids, running_project_ids
from .services.runner import (
    recover_stuck_runner,
    run_once,
    runner_interval,
    runner_pid_path,
    runner_touch_beat,
    settle_stopping_projects,
    stop_all_agents,
    unstick_interval,
    worker_takeover,
)

BEAT_EVERY = 5.0


class WorkerBusy(RuntimeError):
    """Another worker holds the lock."""


def _stamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class _Log:
    def __init__(self, out: TextIO, err: TextIO) -> None:
        self.out = out
        self.err = err

    def line(self, text: str) -> None:
        self.out.write(_stamp() + " " + text + "\n")
        self.out.flush()

    def error(self, text: str) -> None:
        self.err.write(_stamp() + " " + text + "\n")
        self.err.flush()


WORKER_LOCK = ("worker",)


def _lock(db: Connection, pid_path: str) -> None:
    """The worker singleton: a session-level advisory lock on the worker's own connection, held for the life of
    the worker (Postgres releases it if the process dies). Raises WorkerBusy."""
    if try_session_lock(db, *WORKER_LOCK):
        return
    other = 0
    if os.path.isfile(pid_path):
        with open(pid_path, encoding="utf-8", errors="replace") as p:
            other = to_int(trim(p.read()))
    raise WorkerBusy("Another worker is running" + (" (pid " + str(other) + ")" if other > 0 else "") + ".")


def _owns_pid_file(pid_path: str, pid: int) -> bool:
    if not os.path.isfile(pid_path):
        return False
    with open(pid_path, encoding="utf-8", errors="replace") as fh:
        return to_int(trim(fh.read())) == pid


def tick_run(db: Connection) -> str | None:
    """One runner tick. None when no project is started or finishing."""
    settle_stopping_projects(db)
    if active_project_ids(db) == []:
        return None
    return run_once(db, running_project_ids(db))


def tick_github_step(db: Connection) -> str:
    """The webhook fallback: poll GitHub through the App (configs and tracked pull requests). '' without an App."""
    from .services.github_sync import tick_github

    return tick_github(db)


def tick_jobs_step(db: Connection) -> str:
    """The jobs API's clock: expired leases go back to the queue, and pull requests with no CI for
    CI_NONE_MINUTES are blocked. Runs whether or not a project is started."""
    from .services.jobs import tick

    return tick(db)


def tick_blocked_step(db: Connection) -> str:
    """Count blocked tickets per project and email owners when a project goes above the alert line."""
    from .services.email import tick_blocked_alerts

    return tick_blocked_alerts(db)


def tick_unstick(db: Connection) -> str:
    return recover_stuck_runner(db)


def run_worker(
    stop: threading.Event,
    out: TextIO | None = None,
    err: TextIO | None = None,
    interval: float | None = None,
    unstick_every: float | None = None,
    ready: Callable[[], None] | None = None,
) -> int:
    """The worker loop until stop is set. Returns the exit code. interval and unstick_every default to
    RUNNER_INTERVAL_SECONDS and UNSTICK_INTERVAL_SECONDS (tests pass fractions of a second)."""
    log = _Log(out or sys.stdout, err or sys.stderr)
    pid_path = runner_pid_path()
    try:
        db = open_database()
    except Exception as e:  # noqa: BLE001
        log.error(str(e))
        return 1
    try:
        _lock(db, pid_path)
    except (WorkerBusy, OSError) as e:
        log.error(str(e))
        db.close()
        return 1
    pid = os.getpid()
    try:
        directory = os.path.dirname(pid_path)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        with open(pid_path, "w", encoding="utf-8") as fh:
            fh.write(str(pid))
        runner_touch_beat()
        every = float(interval if interval is not None else runner_interval())
        unstick = float(unstick_every if unstick_every is not None else unstick_interval())
        log.line("worker " + str(pid) + " started: " + worker_takeover(db))
        if ready is not None:
            ready()
        next_run = 0.0
        next_unstick = 0.0
        while not stop.is_set():
            now = time.monotonic()
            if now >= next_run:
                runner_touch_beat()
                try:
                    line = tick_run(db)
                    if line is not None:
                        log.line(line)
                except Exception as e:  # noqa: BLE001 - one bad tick never ends the worker
                    log.error(str(e))
                try:
                    line = tick_github_step(db)
                    if line:
                        log.line(line)
                except Exception as e:  # noqa: BLE001
                    log.error("github: " + str(e))
                try:
                    line = tick_jobs_step(db)
                    if line:
                        log.line("jobs: " + line)
                except Exception as e:  # noqa: BLE001
                    log.error("jobs: " + str(e))
                try:
                    line = tick_blocked_step(db)
                    if line:
                        log.line("blocked: " + line)
                except Exception as e:  # noqa: BLE001
                    log.error("blocked: " + str(e))
                next_run = time.monotonic() + every
            if stop.is_set():
                break
            if now >= next_unstick:
                runner_touch_beat()
                try:
                    log.line("unstick: " + tick_unstick(db))
                except Exception as e:  # noqa: BLE001
                    log.error("unstick: " + str(e))
                next_unstick = time.monotonic() + unstick
            if db.closed or db.raw.broken:
                # The database went away (restart, network): the worker lock went with the session. Exit so the
                # supervisor starts a new worker, which takes the lock again.
                log.error("The database connection was lost; exiting.")
                return 1
            runner_touch_beat()
            wait = min(next_run, next_unstick) - time.monotonic()
            stop.wait(max(0.0, min(BEAT_EVERY, wait)))
        # The app is stopping: stop its agents too, so nothing keeps working on the repos without it.
        try:
            log.line("worker stopped: " + stop_all_agents(db, "Stopped because the app was stopped."))
        except Exception as e:  # noqa: BLE001
            log.error(str(e))
        return 0
    finally:
        if _owns_pid_file(pid_path, pid):
            os.unlink(pid_path)
        db.close()  # ends the session: the worker lock goes with it


def worker_main() -> int:
    """`ticket-runner worker`: boot, handle SIGTERM and SIGINT, run until one arrives."""
    try:
        boot()
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(str(e) + "\n")
        return 1
    stop = threading.Event()

    def handle(signum, frame) -> None:  # noqa: ARG001
        stop.set()

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    return run_worker(stop)

