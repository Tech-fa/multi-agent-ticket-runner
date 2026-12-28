"""The SQLite schema of the PHP app and of the SQLite-era Python server, and `ticket-runner migrate-from-sqlite`,
which copies such a file into Postgres once.

Only migrate-from-sqlite uses this module. migrate() here is the old SQLite migrate (without adopting a board
with no project: that runs on Postgres after the copy), so a file from any earlier version is first brought up to
the last SQLite schema, on a temporary copy, and then copied table by table.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from typing import Any, Callable
from urllib.parse import quote

Row = dict[str, Any]


def _dict_row(cursor: sqlite3.Cursor, row: tuple) -> Row:
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, timeout=5.0)
    db.row_factory = _dict_row
    return db


def _value(db: sqlite3.Connection, sql: str, params: dict | None = None) -> Any:
    row = db.execute(sql, params or {}).fetchone()
    return None if row is None else next(iter(row.values()))


# --- the old SQLite schema ----------------------------------------------------------------------------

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
    _migrate_human_loop(db)
    _migrate_blocked_from(db)


def _migrate_blocked_from(db: sqlite3.Connection) -> None:
    add_missing_columns(db, "tickets", {
        "blocked_from": "TEXT NOT NULL DEFAULT ''",
        "help_steps": "TEXT NOT NULL DEFAULT ''",
        "help_reply": "TEXT NOT NULL DEFAULT ''",
    })


def _migrate_human_loop(db: sqlite3.Connection) -> None:
    add_missing_columns(db, "tickets", {"human_approval": "INTEGER NOT NULL DEFAULT 0"})
    add_missing_columns(db, "epics", {"human_approval": "INTEGER NOT NULL DEFAULT 0"})
    add_missing_columns(db, "projects", {
        "human_interview": "INTEGER NOT NULL DEFAULT 0",
        "testing_branch": "TEXT NOT NULL DEFAULT ''",
    })


def _migrate_budgets(db: sqlite3.Connection) -> None:
    """Token budgets per project: the most tokens a user wants their agents to spend on one project per day, week
    or month (soft: trun and next_job stop handing out new jobs once it is reached). max_tokens NULL means no limit."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS user_budgets (
            user_id INTEGER NOT NULL,
            project_id INTEGER NOT NULL,
            max_tokens BIGINT,
            period TEXT NOT NULL DEFAULT 'week',
            timezone TEXT NOT NULL DEFAULT 'UTC',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (user_id, project_id)
        )"""
    )
    # budget_status sums one user's runs in one project by started_at on every next_job.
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
        "owner_wait_note": "TEXT NOT NULL DEFAULT ''",
        "owner_wait_notified": "INTEGER NOT NULL DEFAULT 0",
        "help_watch": "TEXT NOT NULL DEFAULT ''",
        "help_ready": "TEXT NOT NULL DEFAULT ''",
        "help_ready_mailed": "INTEGER NOT NULL DEFAULT 0",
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
    add_missing_columns(db, "pr_state", {
        "mergeable_state": "TEXT NOT NULL DEFAULT ''",
        "review_decision": "TEXT NOT NULL DEFAULT ''",
        "requested_reviewers": "TEXT NOT NULL DEFAULT '[]'",
        "files": "TEXT NOT NULL DEFAULT '[]'",
        "reread_soon": "INTEGER NOT NULL DEFAULT 0",
    })
    add_missing_columns(db, "projects", {"codeowners": "TEXT NOT NULL DEFAULT ''"})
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
        "config_file_keys": "TEXT NOT NULL DEFAULT '[]'",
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
            last_used_address TEXT NOT NULL DEFAULT '',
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


def _rebuild_scoped_table(db: sqlite3.Connection, table: str, create_sql: str, columns: str) -> None:
    """Rebuild a reference table so each project can have its own rows. Existing rows stay on project 0."""
    sql = _value(db, "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t", {"t": table}) or ""
    if sql == "" or "project_id" in sql:
        return
    old = table + "_old"
    db.execute(f"ALTER TABLE {table} RENAME TO {old}")
    db.execute(create_sql)
    db.execute(f"INSERT INTO {table} (project_id, {columns}) SELECT 0, {columns} FROM {old}")
    db.execute(f"DROP TABLE {old}")


# --- the copy into Postgres ---------------------------------------------------------------------------

INTEGER_TYPES = ("smallint", "integer", "bigint")


def _to_int(value: Any) -> int | None:
    """SQLite stores what it is given: '' or '3' or 3.0 in an INTEGER column. PHP (int) rules: junk is 0."""
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = (value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)).strip()
    if text == "":
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except ValueError:
            return 0


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, float):
        return value
    if isinstance(value, int):
        return float(value)
    text = (value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)).strip()
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return 0.0


def _to_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    elif not isinstance(value, str):
        value = str(value)
    return value.replace("\x00", "")  # Postgres text cannot hold NUL


def _coercer(data_type: str, nullable: bool) -> Callable[[Any], Any]:
    if data_type in INTEGER_TYPES:
        convert: Callable[[Any], Any] = _to_int
        empty: Any = 0
    elif data_type == "double precision":
        convert, empty = _to_float, 0.0
    else:
        convert, empty = _to_text, ""

    def coerce(value: Any) -> Any:
        out = convert(value)
        return empty if out is None and not nullable else out

    return coerce


def _backup(source: str, target: str) -> None:
    """A consistent copy of the file through SQLite's backup API, the source opened read-only."""
    src = sqlite3.connect("file:" + quote(os.path.abspath(source)) + "?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def migrate_from_sqlite(source: str, url: str | None = None, force: bool = False) -> tuple[dict[str, tuple[int, int]], int | None]:
    """Copy every table of the SQLite file into the (empty) Postgres database in one transaction, ids kept,
    then reset the identity sequences. Returns ({table: (rows in SQLite, rows in Postgres)}, adopted): the counts
    are taken right after the copy; adopted is the id of the project made for a board that had none, else None.

    The file is never written: it is copied to a temp folder and the old SQLite migrate runs on the copy, so a
    file from an older version works. A target that has any rows is refused unless force, which empties it."""
    from .db import TABLES, fetch_all, fetch_value, lock, open_database, transaction

    if not os.path.isfile(source):
        raise ValueError("No SQLite file at " + source + ".")
    tmp = tempfile.mkdtemp(prefix="trun-sqlite-")
    try:
        copy = os.path.join(tmp, "copy.sqlite")
        _backup(source, copy)
        lite = connect(copy)
        try:
            lite.execute("BEGIN IMMEDIATE")
            migrate(lite)
            lite.execute("COMMIT")
            have = {str(r["name"]) for r in lite.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
            pg = open_database(url)
            try:
                with transaction(pg):
                    lock(pg, "migrate")
                    filled = [t for t in TABLES if fetch_value(pg, f"SELECT EXISTS (SELECT 1 FROM {t})")]
                    if filled and not force:
                        raise ValueError("The Postgres database is not empty (" + ", ".join(filled)
                                         + " have rows). Use --force to replace its data.")
                    pg.execute("TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY")
                    counts: dict[str, tuple[int, int]] = {}
                    for table in TABLES:
                        if table not in have:
                            counts[table] = (0, 0)
                            continue
                        counts[table] = (_copy_table(lite, pg, table), 0)
                    for table in TABLES:
                        for col in fetch_all(pg, """SELECT column_name FROM information_schema.columns
                                                     WHERE table_schema = current_schema() AND table_name = :t
                                                       AND is_identity = 'YES'""", {"t": table}):
                            name = str(col["column_name"])
                            pg.execute(f"""SELECT setval(pg_get_serial_sequence('{table}', '{name}'),
                                                         COALESCE(MAX({name}), 1), MAX({name}) IS NOT NULL) FROM {table}""")
                    for table in TABLES:
                        counts[table] = (counts[table][0], int(fetch_value(pg, f"SELECT COUNT(*) FROM {table}") or 0))
                    # A board with tickets and no project becomes a project (the old open_database did this).
                    from .services.projects import adopt_existing_board

                    before = fetch_value(pg, "SELECT MAX(id) FROM projects")
                    adopt_existing_board(pg)
                    after = fetch_value(pg, "SELECT MAX(id) FROM projects")
                    adopted = int(after) if after is not None and after != before else None
            finally:
                pg.close()
        finally:
            lite.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return counts, adopted


def _copy_table(lite: sqlite3.Connection, pg: Any, table: str) -> int:
    """COPY the rows of one table, in rowid order (job_runs.seq numbers them in that order)."""
    from .db import fetch_all

    target = fetch_all(pg, """SELECT column_name, data_type, is_nullable, is_identity, is_generated
                              FROM information_schema.columns
                              WHERE table_schema = current_schema() AND table_name = :t ORDER BY ordinal_position""",
                       {"t": table})
    source = {str(r["name"]) for r in lite.execute(f"PRAGMA table_info({table})").fetchall()}
    columns = [c for c in target if str(c["column_name"]) in source and str(c["column_name"]) != "seq"]
    names = [str(c["column_name"]) for c in columns]
    coerce = [_coercer(str(c["data_type"]), str(c["is_nullable"]) == "YES") for c in columns]
    n = 0
    with pg.raw.cursor() as cur:
        with cur.copy(f"COPY {table} ({', '.join(names)}) FROM STDIN") as copy:
            for row in lite.execute(f"SELECT {', '.join(names)} FROM {table} ORDER BY rowid"):
                copy.write_row([fn(row[name]) for fn, name in zip(coerce, names)])
                n += 1
    return n
