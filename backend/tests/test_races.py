"""Race conditions: concurrent webhook deliveries, out-of-order pull request events, and two processes
migrating the same database file at once."""

from __future__ import annotations

import subprocess
import sys
import threading

from ticket_runner.db import connect, fetch_value, forget_migrations, open_database
from ticket_runner.services import github_sync

REPO = "acme/shop"
SHA = "a" * 40


def _db_with_pr(path: str) -> None:
    db = open_database(path)
    db.execute(
        """INSERT INTO projects (name, created_at, updated_at, github_repo, installation_id)
           VALUES ('shop', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', :r, 7)""",
        {"r": REPO},
    )
    github_sync.upsert_pr(db, REPO, {"number": 5, "head": {"sha": SHA, "ref": "S-1"}, "state": "open",
                                     "updated_at": "2026-01-01T10:00:00Z"})
    db.close()


def test_concurrent_check_runs_lose_no_update(tmp_path, monkeypatch):
    """Twenty check_run deliveries for one commit, handled at the same time on separate connections (as
    uvicorn's thread pool does): every check's result must be in the stored set afterwards."""
    path = str(tmp_path / "t.sqlite")
    _db_with_pr(path)
    monkeypatch.setattr(github_sync, "on_pr_state_changed", lambda db, row: None)
    names = [f"check-{i}" for i in range(20)]
    start = threading.Barrier(len(names))
    errors: list[BaseException] = []

    def deliver(name: str) -> None:
        db = open_database(path)
        try:
            start.wait()
            github_sync.handle_event(db, "check_run", {
                "repository": {"full_name": REPO},
                "check_run": {"name": name, "head_sha": SHA, "status": "completed", "conclusion": "success",
                              "html_url": "https://example.test/" + name, "pull_requests": [{"number": 5}]},
            }, None)
        except BaseException as e:  # noqa: BLE001 - surfaced below
            errors.append(e)
        finally:
            db.close()

    threads = [threading.Thread(target=deliver, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [], errors
    row = github_sync.pr_state_row(open_database(path), REPO, 5)
    runs = (row["checks"] or {}).get("runs") or {}
    assert sorted(runs) == sorted(names), f"lost check results: {sorted(set(names) - set(runs))}"


def test_a_late_older_pull_request_event_does_not_overwrite_a_newer_one(tmp_path):
    path = str(tmp_path / "t.sqlite")
    _db_with_pr(path)
    db = open_database(path)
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


_MIGRATE = """
import sys
from ticket_runner.db import open_database
db = open_database(sys.argv[1])
print(db.execute("SELECT COUNT(*) AS n FROM pragma_table_info('tickets')").fetchone()["n"])
"""


def test_two_processes_migrating_a_new_database_at_once(tmp_path):
    """The web process and the worker start together on a fresh install: both migrate, neither fails."""
    for attempt in range(3):
        path = str(tmp_path / f"fresh-{attempt}.sqlite")
        procs = [subprocess.Popen([sys.executable, "-c", _MIGRATE, path], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for _ in range(4)]
        results = [p.communicate(timeout=60) for p in procs]
        for p, (out, err) in zip(procs, results):
            assert p.returncode == 0, err
        counts = {out.strip() for out, _ in results}
        assert len(counts) == 1, counts


def test_migrations_run_once_per_process_and_again_after_forget(tmp_path):
    path = str(tmp_path / "t.sqlite")
    open_database(path).close()
    raw = connect(path)
    raw.execute("ALTER TABLE tickets RENAME COLUMN bug_of TO bug_of_old")
    raw.close()
    db = open_database(path)  # already migrated in this process: not checked again
    assert fetch_value(db, "SELECT COUNT(*) FROM pragma_table_info('tickets') WHERE name = 'bug_of'") == 0
    forget_migrations()
    db = open_database(path)
    assert fetch_value(db, "SELECT COUNT(*) FROM pragma_table_info('tickets') WHERE name = 'bug_of'") == 1
