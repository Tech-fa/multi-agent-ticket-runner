"""SQLite access. Replaces open_database() and the migrate_* functions of the PHP app.

The schema is the one the PHP app creates, so an existing data/tickets.sqlite opens unchanged.
The connection is in autocommit mode (isolation_level=None) so the services control
transactions themselves, exactly like the PHP code: `BEGIN IMMEDIATE` ... `COMMIT`.
Rows come back as plain dicts, like PDO::FETCH_ASSOC.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from typing import Any, Iterable

from .config import app_root, data_dir, env_value

Row = dict[str, Any]


def _dict_row(cursor: sqlite3.Cursor, row: tuple) -> Row:
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, timeout=5.0, check_same_thread=False)
    db.row_factory = _dict_row
    db.execute("PRAGMA busy_timeout = 5000")
    if path != ":memory:":
        _use_wal(db)
    return db


def _use_wal(db: sqlite3.Connection, attempts: int = 100) -> None:
    """Switch the file to WAL once. WAL is stored in the file, so later connections find it set. The switch
    needs an exclusive lock and SQLite's busy timeout does not cover it, so two processes opening a new file at
    the same moment (web and worker on a fresh install) can see "database is locked": retry for a few seconds."""
    for attempt in range(attempts):
        try:
            mode = db.execute("PRAGMA journal_mode").fetchone()
            if mode is not None and str(next(iter(mode.values()))).lower() == "wal":
                return
            db.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() and "busy" not in str(e).lower() or attempt == attempts - 1:
                raise
            time.sleep(0.05)


def database_path() -> str:
    return env_value("SQLITE_PATH", os.path.join(data_dir(), "tickets.sqlite"))


def open_database(path: str | None = None) -> sqlite3.Connection:
    path = path or database_path()
    if path != ":memory:":
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
    db = connect(path)
    if path == ":memory:":
        migrate(db)
        return db
    key = os.path.realpath(path)
    if key not in _MIGRATED:
        with _MIGRATE_LOCK:
            if key not in _MIGRATED:
                migrate_locked(db)
                _MIGRATED.add(key)
    return db


# Paths this process has already migrated. Migrating on every request (as the PHP did) is wasted work, and two
# processes (web and worker) migrating at the same moment could both try the same ALTER TABLE.
_MIGRATED: set[str] = set()
_MIGRATE_LOCK = threading.Lock()


def migrate_locked(db: sqlite3.Connection) -> None:
    """migrate() inside BEGIN IMMEDIATE: SQLite DDL is transactional, so a second process waits for the write
    lock (busy_timeout) and then finds every table and column already there."""
    with transaction(db):
        migrate(db)


def forget_migrations() -> None:
    """Tests that replace a database file at the same path call this so the next open migrates it again."""
    with _MIGRATE_LOCK:
        _MIGRATED.clear()


def memory_db() -> sqlite3.Connection:
    """A migrated in-memory database (tests)."""
    db = connect(":memory:")
    migrate(db)
    return db


# --- query helpers ---------------------------------------------------------------------------

def fetch_one(db: sqlite3.Connection, sql: str, params: dict | Iterable | None = None) -> Row | None:
    return db.execute(sql, params or {}).fetchone()


def fetch_all(db: sqlite3.Connection, sql: str, params: dict | Iterable | None = None) -> list[Row]:
    return db.execute(sql, params or {}).fetchall()


def fetch_value(db: sqlite3.Connection, sql: str, params: dict | Iterable | None = None) -> Any:
    row = db.execute(sql, params or {}).fetchone()
    if row is None:
        return None
    return next(iter(row.values()))


def sql_int_in(prefix: str, ids: Iterable[Any]) -> tuple[str, dict[str, int]]:
    """Placeholders and bound ints for an IN list (projects.php sql_int_in)."""
    holders: list[str] = []
    params: dict[str, int] = {}
    for i, value in enumerate(ids):
        name = f"{prefix}{i}"
        holders.append(":" + name)
        params[name] = int(value)
    return ", ".join(holders), params


class transaction:
    """`with transaction(db):` runs BEGIN IMMEDIATE, then COMMIT, or ROLLBACK on an exception.

    Inside an open transaction it becomes a SAVEPOINT instead, so a caller can run a service's whole change
    in its own transaction (approving a proposal), or run it and roll it back (checking a proposal)."""

    _depth = 0

    def __init__(self, db: sqlite3.Connection, mode: str = "IMMEDIATE") -> None:
        self.db = db
        self.mode = mode
        self.savepoint = ""

    def __enter__(self) -> sqlite3.Connection:
        if self.db.in_transaction:
            transaction._depth += 1
            self.savepoint = "sp_" + str(transaction._depth)
            self.db.execute("SAVEPOINT " + self.savepoint)
        else:
            self.db.execute("BEGIN " + self.mode)
        return self.db

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self.savepoint != "":
            if exc_type is not None and self.db.in_transaction:
                self.db.execute("ROLLBACK TO " + self.savepoint)
            if self.db.in_transaction:
                self.db.execute("RELEASE " + self.savepoint)
            return False
        if exc_type is None:
            self.db.execute("COMMIT")
        elif self.db.in_transaction:
            self.db.execute("ROLLBACK")
        return False


# --- schema ----------------------------------------------------------------------------------

def table_columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {str(r["name"]) for r in db.execute(f"PRAGMA table_info({table})").fetchall()}


def add_missing_columns(db: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    have = table_columns(db, table)
    for name, ddl in columns.items():
        if name not in have:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def migrate(db: sqlite3.Connection) -> None:
    """migrate_tickets() and everything it calls, in the same order."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY,
            ticket_key TEXT NOT NULL UNIQUE,
            summary TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'todo',
            help_note TEXT NOT NULL DEFAULT '',
            pr_urls TEXT NOT NULL DEFAULT '',
            evidence TEXT NOT NULL DEFAULT '',
            pr_comments TEXT NOT NULL DEFAULT '',
            claim_boost INTEGER NOT NULL DEFAULT 0,
            review_epoch TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS ticket_seq (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            n INTEGER NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS attachments (
            id INTEGER PRIMARY KEY,
            ticket_key TEXT NOT NULL,
            filename TEXT NOT NULL,
            stored_name TEXT NOT NULL UNIQUE,
            mime TEXT NOT NULL DEFAULT 'application/octet-stream',
            size INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    _migrate_work_items(db)
    add_missing_columns(db, "tickets", {
        "pr_comments": "TEXT NOT NULL DEFAULT ''",
        "claim_boost": "INTEGER NOT NULL DEFAULT 0",
        "review_epoch": "TEXT NOT NULL DEFAULT ''",
        "checker_returns": "INTEGER NOT NULL DEFAULT 0",
        "quiet_returns": "INTEGER NOT NULL DEFAULT 0",
        # Optional per-ticket run limit in minutes. NULL uses WATCHDOG_MAX_MINUTES.
        "max_minutes": "INTEGER",
        # The ticket this one is a bug in.
        "bug_of": "TEXT NOT NULL DEFAULT ''",
    })
    _migrate_projects(db)
    db.execute(
        """CREATE TABLE IF NOT EXISTS drafts (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            requirement_ids TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            pid INTEGER NOT NULL DEFAULT 0,
            result TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_keys TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS ticket_resources (
            id INTEGER PRIMARY KEY,
            ticket_key TEXT NOT NULL,
            pid INTEGER NOT NULL,
            started INTEGER NOT NULL,
            command TEXT NOT NULL DEFAULT '',
            label TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            cleaned_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    _migrate_users(db)
    _migrate_github(db)
    _migrate_proposals(db)
    _migrate_jobs(db)
    _migrate_budgets(db)


def _migrate_budgets(db: sqlite3.Connection) -> None:
    """Token budgets: the most tokens a user wants their agents to spend per day, week or month (soft: trun and
    next_job stop handing out new jobs once it is reached). max_tokens NULL means no limit."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS user_budgets (
            user_id INTEGER PRIMARY KEY,
            max_tokens BIGINT,
            period TEXT NOT NULL DEFAULT 'week',
            timezone TEXT NOT NULL DEFAULT 'UTC',
            updated_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    # budget_status sums one user's runs by started_at on every next_job.
    db.execute("CREATE INDEX IF NOT EXISTS job_runs_user_started ON job_runs (user_id, started_at)")


def _migrate_jobs(db: sqlite3.Connection) -> None:
    """Phase 2 step 4: agents on people's machines take jobs (implement, review, draft) through the API.

    The five ticket statuses stay. The sub-states are columns: in_progress with a claim is implementing;
    in_review with ci_state 'pending' awaits CI, with 'passed' and no reviewer is ready for review, with a
    reviewer lease is being reviewed, and with approved_head_sha set is approved and waits for a merge job."""
    add_missing_columns(db, "tickets", {
        "assignee_id": "INTEGER",
        "author_user_id": "INTEGER",
        "claim_user_id": "INTEGER",
        "claim_machine": "TEXT NOT NULL DEFAULT ''",
        "claim_agent": "TEXT NOT NULL DEFAULT ''",
        "claim_run_id": "TEXT NOT NULL DEFAULT ''",
        "lease_expires_at": "TEXT NOT NULL DEFAULT ''",
        "reviewer_user_id": "INTEGER",
        "review_run_id": "TEXT NOT NULL DEFAULT ''",
        "review_lease_expires_at": "TEXT NOT NULL DEFAULT ''",
        # '' (no pull request yet) | pending | passed | failed | none
        "ci_state": "TEXT NOT NULL DEFAULT ''",
        "ci_since": "TEXT NOT NULL DEFAULT ''",
        "head_sha": "TEXT NOT NULL DEFAULT ''",
        "review_rounds": "INTEGER NOT NULL DEFAULT 0",
        # Approved but not merged yet (in_review with approved_head_sha set): a merge job merges it.
        "approved_by_user_id": "INTEGER",
        "approved_head_sha": "TEXT NOT NULL DEFAULT ''",
        "approved_at": "TEXT NOT NULL DEFAULT ''",
        "merge_run_id": "TEXT NOT NULL DEFAULT ''",
        "merge_lease_expires_at": "TEXT NOT NULL DEFAULT ''",
        "merge_failures": "INTEGER NOT NULL DEFAULT 0",
    })
    db.execute(
        """CREATE TABLE IF NOT EXISTS job_runs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            project_id INTEGER NOT NULL,
            ticket_key TEXT NOT NULL DEFAULT '',
            draft_id INTEGER,
            user_id INTEGER NOT NULL,
            machine TEXT NOT NULL DEFAULT '',
            agent TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL DEFAULT '',
            last_heartbeat TEXT NOT NULL DEFAULT '',
            lease_expires_at TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cache_read_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL,
            usage_source TEXT NOT NULL DEFAULT 'unavailable'
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS job_runs_open ON job_runs (ended_at, lease_expires_at)")
    db.execute("CREATE INDEX IF NOT EXISTS job_runs_user ON job_runs (user_id, ended_at)")
    db.execute("CREATE INDEX IF NOT EXISTS job_runs_ticket ON job_runs (ticket_key)")
    add_missing_columns(db, "pr_state", {"comments": "TEXT NOT NULL DEFAULT '[]'"})
    # GitHub's own updated_at of the last pull request object stored: webhooks can arrive out of order.
    add_missing_columns(db, "pr_state", {"gh_updated_at": "TEXT NOT NULL DEFAULT ''"})
    # A merge job claimed while GitHub had not computed mergeable yet (null): its failure does not count.
    add_missing_columns(db, "job_runs", {"mergeable_unknown": "INTEGER NOT NULL DEFAULT 0"})


def _migrate_proposals(db: sqlite3.Connection) -> None:
    """Phase 2 step 3: a member's change waits as a proposal for an owner; events make the ticket history."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS change_requests (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            target_key TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL DEFAULT '{}',
            base_updated_at TEXT NOT NULL DEFAULT '',
            base_hash TEXT NOT NULL DEFAULT '',
            files TEXT NOT NULL DEFAULT '[]',
            proposed_by_user_id INTEGER NOT NULL,
            via TEXT NOT NULL DEFAULT 'web',
            from_ticket TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            decided_by INTEGER,
            decided_at TEXT NOT NULL DEFAULT '',
            decision_note TEXT NOT NULL DEFAULT '',
            result TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS change_requests_project ON change_requests (project_id, status)")
    db.execute("CREATE INDEX IF NOT EXISTS change_requests_user ON change_requests (proposed_by_user_id, status)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL DEFAULT 0,
            ticket_key TEXT NOT NULL DEFAULT '',
            user_id INTEGER,
            kind TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS events_ticket ON events (ticket_key, id)")


def _migrate_github(db: sqlite3.Connection) -> None:
    """Phase 2 step 2: a project is a GitHub repository read through the server's GitHub App."""
    add_missing_columns(db, "projects", {
        "github_repo": "TEXT NOT NULL DEFAULT ''",
        "installation_id": "INTEGER",
        "review_threshold": "INTEGER NOT NULL DEFAULT 3",
        "default_branch": "TEXT NOT NULL DEFAULT ''",
        "config_sha": "TEXT NOT NULL DEFAULT ''",
        "config_json": "TEXT NOT NULL DEFAULT ''",
        "config_error": "TEXT NOT NULL DEFAULT ''",
        "config_warnings": "TEXT NOT NULL DEFAULT ''",
        "config_checked_at": "TEXT NOT NULL DEFAULT ''",
    })
    db.execute(
        """CREATE TABLE IF NOT EXISTS project_skill_cache (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            sha TEXT NOT NULL DEFAULT '',
            size INTEGER NOT NULL DEFAULT 0,
            content TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'always',
            fetched_at TEXT NOT NULL,
            UNIQUE (project_id, path)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS github_deliveries (
            delivery_id TEXT PRIMARY KEY,
            event TEXT NOT NULL DEFAULT '',
            received_at TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS pr_state (
            repo TEXT NOT NULL COLLATE NOCASE,
            number INTEGER NOT NULL,
            head_ref TEXT NOT NULL DEFAULT '',
            head_sha TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT '',
            merged INTEGER NOT NULL DEFAULT 0,
            mergeable INTEGER,
            author_login TEXT NOT NULL DEFAULT '',
            reviews TEXT NOT NULL DEFAULT '{}',
            checks TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (repo, number)
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS pr_state_sha ON pr_state (repo, head_sha)")


def _migrate_users(db: sqlite3.Connection) -> None:
    """Phase 2: people (GitHub sign-in or the break-glass login), project membership, API tokens, device login."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            github_id INTEGER UNIQUE,
            login TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL DEFAULT '',
            avatar_url TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'user',
            created_at TEXT NOT NULL,
            last_login_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS project_members (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            status TEXT NOT NULL DEFAULT 'pending',
            requested_at TEXT NOT NULL,
            decided_by INTEGER,
            decided_at TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            decision_note TEXT NOT NULL DEFAULT '',
            UNIQUE (project_id, user_id)
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS project_members_user ON project_members (user_id, status)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS api_tokens (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            machine TEXT NOT NULL DEFAULT '',
            token_hash TEXT NOT NULL UNIQUE,
            prefix TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_used_at TEXT NOT NULL DEFAULT '',
            revoked_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS device_codes (
            device_code_hash TEXT PRIMARY KEY,
            user_code TEXT NOT NULL UNIQUE,
            machine TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            approved_user_id INTEGER,
            token_issued INTEGER NOT NULL DEFAULT 0
        )"""
    )


def _migrate_work_items(db: sqlite3.Connection) -> None:
    add_missing_columns(db, "tickets", {
        "work_item_id": "TEXT NOT NULL DEFAULT ''",
        "epic": "TEXT NOT NULL DEFAULT ''",
        "phase": "INTEGER",
        "priority": "TEXT NOT NULL DEFAULT ''",
        "estimate_days": "REAL",
        "depends_on": "TEXT NOT NULL DEFAULT ''",
        "sort_order": "INTEGER",
        "queue_order": "INTEGER",
        "spec": "TEXT NOT NULL DEFAULT ''",
    })
    db.execute(
        """CREATE TABLE IF NOT EXISTS epics (
            epic_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS work_item_meta (
            meta_key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )"""
    )


def _migrate_projects(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            directory TEXT NOT NULL DEFAULT '',
            base_branch TEXT NOT NULL DEFAULT 'main',
            checkout_skill TEXT NOT NULL DEFAULT '',
            key_prefix TEXT NOT NULL DEFAULT 'T',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    add_missing_columns(db, "projects", {
        "cypress_directory": "TEXT NOT NULL DEFAULT ''",
        "runner_on": "INTEGER NOT NULL DEFAULT 0",
        "auto_approve": "INTEGER NOT NULL DEFAULT 0",
        "parallel": "INTEGER NOT NULL DEFAULT 1",
    })
    db.execute(
        """CREATE TABLE IF NOT EXISTS project_documents (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS project_styles (
            project_id INTEGER PRIMARY KEY,
            body TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    add_missing_columns(db, "tickets", {"project_id": "INTEGER NOT NULL DEFAULT 0"})
    _rebuild_scoped_table(db, "epics", """
        CREATE TABLE epics (
            project_id INTEGER NOT NULL DEFAULT 0,
            epic_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (project_id, epic_id)
        )""", "epic_id, name, description, sort_order")
    _rebuild_scoped_table(db, "work_item_meta", """
        CREATE TABLE work_item_meta (
            project_id INTEGER NOT NULL DEFAULT 0,
            meta_key TEXT NOT NULL,
            value TEXT NOT NULL,
            PRIMARY KEY (project_id, meta_key)
        )""", "meta_key, value")
    # adopt_existing_board needs the projects service; imported late to avoid a cycle.
    from .services.projects import adopt_existing_board

    adopt_existing_board(db)


def _rebuild_scoped_table(db: sqlite3.Connection, table: str, create_sql: str, columns: str) -> None:
    """Rebuild a reference table so each project can have its own rows. Existing rows stay on project 0."""
    sql = fetch_value(db, "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t", {"t": table}) or ""
    if sql == "" or "project_id" in sql:
        return
    old = table + "_old"
    db.execute(f"ALTER TABLE {table} RENAME TO {old}")
    db.execute(create_sql)
    db.execute(f"INSERT INTO {table} (project_id, {columns}) SELECT 0, {columns} FROM {old}")
    db.execute(f"DROP TABLE {old}")
