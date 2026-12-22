"""`ticket-runner migrate-from-sqlite`: an existing SQLite file (built by the old SQLite schema code) is copied
into the empty Postgres database, ids kept and sequences reset; the file is never written."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ticket_runner import sqlite_legacy
from ticket_runner.cli import app
from ticket_runner.db import TABLES, fetch_all, fetch_one, fetch_value, open_database
from ticket_runner.services.projects import create_project
from ticket_runner.services.tickets import create_todo_ticket

NOW = "2026-03-01T10:00:00+00:00"


def _sqlite_file(path: Path) -> None:
    """A SQLite database of the last SQLite-era schema, with ids that have gaps and SQLite's loose typing."""
    db = sqlite_legacy.connect(str(path))
    sqlite_legacy.migrate(db)
    for pid, name in ((3, "Shop"), (7, "Docs")):
        db.execute("""INSERT INTO projects (id, name, key_prefix, created_at, updated_at, github_repo, installation_id, runner_on)
                      VALUES (:id, :n, :p, :now, :now, :r, 123456789012, 1)""",
                   {"id": pid, "n": name, "p": name[0], "now": NOW, "r": "acme/" + name.lower()})
    db.execute("INSERT INTO users (id, github_id, login, name, created_at) VALUES (4, 99, 'Alice', 'Alice', :now)", {"now": NOW})
    db.execute("INSERT INTO users (id, github_id, login, name, created_at) VALUES (9, NULL, 'admin', 'admin', :now)", {"now": NOW})
    for tid, key, pid, phase in ((2, "S-1", 3, 1), (5, "S-4", 3, ""), (11, "D-9", 7, "2")):
        # phase '' and '2': SQLite keeps whatever it is given in an INTEGER column.
        db.execute("""INSERT INTO tickets (id, ticket_key, summary, created_at, updated_at, project_id, phase, estimate_days,
                                           assignee_id, claim_boost)
                      VALUES (:id, :k, :s, :now, :now, :p, :phase, 1.5, 4, '0')""",
                   {"id": tid, "k": key, "s": "Do " + key, "now": NOW, "p": pid, "phase": phase})
    db.execute("INSERT INTO ticket_seq (id, n) VALUES (1, 41)")
    db.execute("""INSERT INTO job_runs (id, kind, project_id, ticket_key, user_id, started_at, ended_at, input_tokens,
                                        output_tokens, cost_usd, usage_source)
                  VALUES ('run_b', 'implement', 3, 'S-1', 4, :now, :now, 3000000000, 20, 0.5, 'exact')""", {"now": NOW})
    db.execute("""INSERT INTO job_runs (id, kind, project_id, ticket_key, user_id, started_at)
                  VALUES ('run_a', 'review', 3, 'S-1', 4, :now)""", {"now": NOW})
    db.execute("""INSERT INTO pr_state (repo, number, head_sha, state, updated_at, reviews, checks)
                  VALUES ('Acme/Shop', 5, 'abc', 'open', :now, '{}', '{}')""", {"now": NOW})
    db.execute("INSERT INTO events (id, project_id, ticket_key, kind, detail, created_at) VALUES (30, 3, 'S-1', 'x', '{}', :now)",
               {"now": NOW})
    db.execute("INSERT INTO user_budgets (user_id, project_id, max_tokens, period) VALUES (4, 3, 5000000, 'day')")
    db.execute("INSERT INTO epics (project_id, epic_id, name) VALUES (3, 'E1', 'Epic')")
    db.close()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_copy_keeps_ids_and_values_and_resets_the_sequences(tmp_path, pg_database):
    source = tmp_path / "tickets.sqlite"
    _sqlite_file(source)
    before = _digest(source)
    counts, adopted = sqlite_legacy.migrate_from_sqlite(str(source))
    assert adopted is None
    assert _digest(source) == before, "the SQLite file was changed"
    assert set(counts) == set(TABLES)
    assert counts["tickets"] == (3, 3) and counts["projects"] == (2, 2) and counts["job_runs"] == (2, 2)
    assert all(lite == pg for lite, pg in counts.values()), counts

    db = open_database()
    assert [r["id"] for r in fetch_all(db, "SELECT id FROM tickets ORDER BY id")] == [2, 5, 11]
    assert {r["ticket_key"]: r["phase"] for r in fetch_all(db, "SELECT ticket_key, phase FROM tickets")} == {
        "S-1": 1, "S-4": None, "D-9": 2}
    assert fetch_value(db, "SELECT estimate_days FROM tickets WHERE id = 2") == 1.5
    assert fetch_value(db, "SELECT installation_id FROM projects WHERE id = 3") == 123456789012
    run = fetch_one(db, "SELECT * FROM job_runs WHERE id = 'run_b'")
    assert run["input_tokens"] == 3000000000 and run["cost_usd"] == 0.5 and run["usage_source"] == "exact"
    # seq numbers the runs in SQLite's insertion (rowid) order.
    assert [r["id"] for r in fetch_all(db, "SELECT id FROM job_runs ORDER BY seq")] == ["run_b", "run_a"]
    # citext: the login and the repository still match in any case, as with COLLATE NOCASE.
    assert fetch_value(db, "SELECT id FROM users WHERE login = 'alice'") == 4
    assert fetch_value(db, "SELECT number FROM pr_state WHERE repo = 'acme/shop'") == 5

    # New rows continue after the copied ids, and the ticket numbers after the copied counter.
    assert int(create_project(db, "New", "", "main", "", "N")["id"]) == 8
    assert create_todo_ticket(db, "Next", "", "S", 3)["ticket_key"] == "S-42"
    assert fetch_value(db, "SELECT id FROM tickets WHERE ticket_key = 'S-42'") == 12
    db.close()


def test_a_non_empty_target_is_refused_without_force(tmp_path, pg_database):
    source = tmp_path / "tickets.sqlite"
    _sqlite_file(source)
    db = open_database()
    create_project(db, "Already here", "", "main", "", "A")
    db.close()
    with pytest.raises(ValueError, match="not empty"):
        sqlite_legacy.migrate_from_sqlite(str(source))
    db = open_database()
    assert fetch_value(db, "SELECT COUNT(*) FROM projects") == 1, "a refused copy changed the target"
    db.close()
    counts, _ = sqlite_legacy.migrate_from_sqlite(str(source), force=True)
    assert counts["projects"] == (2, 2)
    db = open_database()
    assert [r["name"] for r in fetch_all(db, "SELECT name FROM projects ORDER BY id")] == ["Shop", "Docs"]
    db.close()


def test_a_php_era_file_is_migrated_on_a_copy_and_its_board_becomes_a_project(tmp_path, pg_database, monkeypatch):
    """The oldest PHP schema: only tickets, no projects. The copy is brought up to date first; the board with
    no project is adopted as one (what open_database did with SQLite)."""
    monkeypatch.delenv("REPO_PATH", raising=False)
    monkeypatch.setenv("TICKET_PREFIX", "WI")
    source = tmp_path / "old.sqlite"
    db = sqlite_legacy.connect(str(source))
    db.execute("""CREATE TABLE tickets (id INTEGER PRIMARY KEY, ticket_key TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '',
                  description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo', help_note TEXT NOT NULL DEFAULT '',
                  pr_urls TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL)""")
    db.execute("CREATE TABLE epics (epic_id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', "
               "sort_order INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT INTO epics (epic_id, name) VALUES ('E1', 'Old epic')")
    for i in (1, 2):
        db.execute("INSERT INTO tickets (ticket_key, summary, created_at, updated_at) VALUES (:k, 'Old', :now, :now)",
                   {"k": f"WI-00{i}", "now": NOW})
    db.close()
    before = _digest(source)

    result = CliRunner().invoke(app, ["migrate-from-sqlite", str(source)])
    assert result.exit_code == 0, result.output
    assert "Copied." in result.output and "new project" in result.output and _digest(source) == before
    pg = open_database()
    projects = fetch_all(pg, "SELECT id, key_prefix FROM projects")
    assert len(projects) == 1 and projects[0]["key_prefix"] == "WI"
    pid = projects[0]["id"]
    assert fetch_value(pg, "SELECT COUNT(*) FROM tickets WHERE project_id = :p", {"p": pid}) == 2
    assert fetch_value(pg, "SELECT project_id FROM epics WHERE epic_id = 'E1'") == pid
    pg.close()

    again = CliRunner().invoke(app, ["migrate-from-sqlite", str(source)])
    assert again.exit_code == 1 and "--force" in again.output


def test_a_missing_file_is_an_error(tmp_path, pg_database):
    result = CliRunner().invoke(app, ["migrate-from-sqlite", str(tmp_path / "nope.sqlite")])
    assert result.exit_code == 1 and "No SQLite file" in result.output
