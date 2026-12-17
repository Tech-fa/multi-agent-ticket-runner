"""Race conditions on real separate Postgres connections: concurrent webhook deliveries, out-of-order pull request
events, agents asking for work at the same moment, and two processes migrating the same database at once."""

from __future__ import annotations

import subprocess
import sys
import threading

import pytest

from _jobs_fixtures import at, member, project, ticket, user
from _pg_fixtures import new_database
from ticket_runner.db import connect, fetch_value, forget_migrations, open_database
from ticket_runner.services import github_sync, jobs
from ticket_runner.services.tickets import claim_next_ticket

REPO = "acme/shop"
SHA = "a" * 40


def _db_with_pr(url: str) -> None:
    db = open_database(url)
    db.execute(
        """INSERT INTO projects (name, created_at, updated_at, github_repo, installation_id)
           VALUES ('shop', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', :r, 7)""",
        {"r": REPO},
    )
    github_sync.upsert_pr(db, REPO, {"number": 5, "head": {"sha": SHA, "ref": "S-1"}, "state": "open",
                                     "updated_at": "2026-01-01T10:00:00Z"})
    db.close()


def _at_once(n: int, work) -> tuple[list, list[BaseException]]:
    """Run work(i, db) in n threads, each on its own connection, released together. (results, errors)"""
    start = threading.Barrier(n)
    results: list = [None] * n
    errors: list[BaseException] = []

    def go(i: int) -> None:
        db = open_database()
        try:
            start.wait()
            results[i] = work(i, db)
        except BaseException as e:  # noqa: BLE001 - surfaced by the caller
            errors.append(e)
        finally:
            db.close()

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results, errors


def test_concurrent_check_runs_lose_no_update(pg_database, monkeypatch):
    """Twenty check_run deliveries for one commit, handled at the same time on separate connections (as
    uvicorn's thread pool does): every check's result must be in the stored set afterwards."""
    _db_with_pr(pg_database)
    monkeypatch.setattr(github_sync, "on_pr_state_changed", lambda db, row: None)
    names = [f"check-{i}" for i in range(20)]

    def deliver(i: int, db) -> None:
        github_sync.handle_event(db, "check_run", {
            "repository": {"full_name": REPO},
            "check_run": {"name": names[i], "head_sha": SHA, "status": "completed", "conclusion": "success",
                          "html_url": "https://example.test/" + names[i], "pull_requests": [{"number": 5}]},
        }, None)

    _, errors = _at_once(len(names), deliver)
    assert errors == [], errors
    row = github_sync.pr_state_row(open_database(), REPO, 5)
    runs = (row["checks"] or {}).get("runs") or {}
    assert sorted(runs) == sorted(names), f"lost check results: {sorted(set(names) - set(runs))}"


def test_a_late_older_pull_request_event_does_not_overwrite_a_newer_one(pg_database):
    _db_with_pr(pg_database)
    db = open_database()
    newer = "b" * 40
    github_sync.upsert_pr(db, REPO, {"number": 5, "head": {"sha": newer, "ref": "S-1"}, "state": "open",
                                     "updated_at": "2026-01-01T10:05:00Z"})
    # The event for the older head commit arrives after the newer one.
    row = github_sync.upsert_pr(db, REPO, {"number": 5, "head": {"sha": SHA, "ref": "S-1"}, "state": "open",
                                           "updated_at": "2026-01-01T10:00:00Z"})
    assert row["head_sha"] == newer and github_sync.pr_state_row(db, REPO, 5)["head_sha"] == newer
    # A payload without updated_at (older callers) still applies, and an equal timestamp applies too.
    github_sync.upsert_pr(db, REPO, {"number": 5, "head": {"sha": newer, "ref": "S-1"}, "state": "closed",
                                     "updated_at": "2026-01-01T10:05:00Z"})
    assert github_sync.pr_state_row(db, REPO, 5)["state"] == "closed"
    # The repository name is case-insensitive (citext), as it was with SQLite's COLLATE NOCASE.
    assert github_sync.pr_state_row(db, "Acme/Shop", 5)["state"] == "closed"


# --- ten agents, five ready tickets ------------------------------------------------------------------------

def _ready_project(n_people: int) -> tuple[int, list[dict]]:
    db = open_database()
    try:
        pid = project(db, parallel=n_people)
        people = [user(db, f"agent{i}", 100 + i) for i in range(n_people)]
        for person in people:
            member(db, pid, person)
        for i in range(1, 6):
            ticket(db, pid, f"S-{i}")
        return pid, people
    finally:
        db.close()


@pytest.mark.parametrize("attempt", range(3))
def test_ten_agents_asking_for_jobs_at_once_share_five_tickets(pg_database, monkeypatch, attempt):
    """10 threads, each on its own connection, call next_job on one project with 5 ready tickets: exactly 5
    get an implement job, each ticket goes to one of them, and the rest get nothing."""
    monkeypatch.delenv("AGENT_QUIET_RETRIES", raising=False)
    monkeypatch.delenv("JOB_LEASE_SECONDS", raising=False)
    pid, people = _ready_project(10)

    results, errors = _at_once(10, lambda i, db: jobs.next_job(db, people[i], f"box-{i}", "claude", kinds=["implement"],
                                                               project_id=pid, now=at(0)))
    assert errors == [], errors
    given = [r for r in results if r is not None]
    keys = [r["ticket"]["key"] for r in given]
    assert len(given) == 5 and sorted(keys) == [f"S-{i}" for i in range(1, 6)], keys
    db = open_database()
    assert fetch_value(db, "SELECT COUNT(*) FROM tickets WHERE status = 'in_progress'") == 5
    assert fetch_value(db, "SELECT COUNT(DISTINCT claim_run_id) FROM tickets WHERE status = 'in_progress'") == 5
    assert fetch_value(db, "SELECT COUNT(*) FROM job_runs WHERE kind = 'implement'") == 5
    db.close()


@pytest.mark.parametrize("attempt", range(3))
def test_ten_runners_claiming_at_once_share_five_tickets(pg_database, attempt):
    """claim_next_ticket (the server runner's claim) from 10 connections at once: 5 claims, no ticket twice."""
    pid, _ = _ready_project(10)
    results, errors = _at_once(10, lambda i, db: claim_next_ticket(db, [pid]))
    assert errors == [], errors
    keys = [r["ticket_key"] for r in results if r is not None]
    assert sorted(keys) == [f"S-{i}" for i in range(1, 6)], keys


def test_the_parallel_limit_holds_when_agents_ask_at_once(pg_database):
    """The project allows 2 at a time: of 10 simultaneous claims, exactly 2 succeed."""
    pid, _ = _ready_project(10)
    db = open_database()
    db.execute("UPDATE projects SET parallel = 2 WHERE id = :p", {"p": pid})
    db.close()
    results, errors = _at_once(10, lambda i, db: claim_next_ticket(db, [pid]))
    assert errors == [], errors
    assert len([r for r in results if r is not None]) == 2


# --- migrations ------------------------------------------------------------------------------------------

_MIGRATE = """
import sys
from ticket_runner.db import fetch_value, open_database
db = open_database(sys.argv[1])
print(fetch_value(db, "SELECT COUNT(*) FROM information_schema.columns WHERE table_name = 'tickets'"))
"""


def test_two_processes_migrating_a_new_database_at_once():
    """The web process and the worker start together on a fresh install: both migrate, neither fails."""
    for attempt in range(3):
        url = new_database(empty=True)
        procs = [subprocess.Popen([sys.executable, "-c", _MIGRATE, url], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for _ in range(4)]
        results = [p.communicate(timeout=60) for p in procs]
        for p, (out, err) in zip(procs, results):
            assert p.returncode == 0, err
        counts = {out.strip() for out, _ in results}
        assert len(counts) == 1 and int(counts.pop()) > 40, results


def test_migrations_run_once_per_process_and_again_after_forget():
    url = new_database(empty=True)
    open_database(url).close()
    raw = connect(url)
    raw.execute("ALTER TABLE tickets DROP COLUMN bug_of")
    raw.close()
    column = "SELECT COUNT(*) FROM information_schema.columns WHERE table_name = 'tickets' AND column_name = 'bug_of'"
    db = open_database(url)  # already migrated in this process: not checked again
    assert fetch_value(db, column) == 0
    db.close()
    forget_migrations()
    db = open_database(url)  # a missing column is added back
    assert fetch_value(db, column) == 1
    db.close()
