"""Postgres access. Replaces open_database() and the migrate_* functions of the PHP app.

The server keeps its data in Postgres (DATABASE_URL). An existing SQLite file of the PHP app or of the
SQLite-era Python server is copied over once with `ticket-runner migrate-from-sqlite` (sqlite_legacy.py).

The services keep the SQLite/PDO style they were ported with:

- `db.execute(sql, {"name": value})` with `:name` placeholders. Connection converts them to psycopg's
  `%(name)s` (string literals, quoted names, comments, `::` casts and `:=` are left alone, and a literal `%` is
  doubled), so the SQL in the services did not change.
- The connection autocommits. `transaction(db)` runs BEGIN ... COMMIT (or ROLLBACK on an exception); inside an
  open transaction it becomes a SAVEPOINT.
- Rows come back as plain dicts, like PDO::FETCH_ASSOC. Booleans are bound and read as 0/1 and integral
  NUMERIC values (SUM over BIGINT) as int, so the values look like SQLite's.

Concurrency: transactions run at READ COMMITTED. Work that reads many rows and then decides (handing out a job,
claiming a ticket, allocating a key, approving a proposal) takes an advisory transaction lock first, see
lock() and lock_project(); a single row that is read, changed and written back is locked with FOR UPDATE.
"""

from __future__ import annotations

import hashlib
import re
import threading
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

import psycopg
from psycopg import adapt
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from .config import env_value

Row = dict[str, Any]

# The schema version migrate() leaves in schema_version. Raise it with a schema change.
SCHEMA_VERSION = 11


# --- types: make Postgres values look like the SQLite ones the services were written for ----------------

class _BoolAsInt(adapt.Dumper):
    """True/False are bound as 1/0: every flag column is an INTEGER, as in SQLite."""

    oid = psycopg.postgres.types["int2"].oid

    def dump(self, obj: Any) -> bytes:
        return b"1" if obj else b"0"


class _BoolLoader(adapt.Loader):
    """A boolean result (a comparison or EXISTS in a SELECT list) reads as 1/0, as SQLite returns it."""

    def load(self, data: Any) -> int:
        return 1 if bytes(data) == b"t" else 0


class _NumericLoader(adapt.Loader):
    """NUMERIC (SUM over BIGINT, AVG): an int when integral, else a float. No column is NUMERIC."""

    def load(self, data: Any) -> int | float:
        text = bytes(data).decode()
        if text.lstrip("-").isdigit():
            return int(text)
        return float(text)


def _configure(raw: psycopg.Connection) -> None:
    raw.adapters.register_dumper(bool, _BoolAsInt)
    raw.adapters.register_loader("bool", _BoolLoader)
    raw.adapters.register_loader("numeric", _NumericLoader)


# --- :name parameters ------------------------------------------------------------------------------------

_TOKENS = re.compile(
    r"""'(?:[^']|'')*'          # a string literal
      | "(?:[^"]|"")*"          # a quoted name
      | --[^\n]*                # a line comment
      | /\*.*?\*/               # a block comment
      | ::                      # a cast
      | :=
      | :([A-Za-z_][A-Za-z0-9_]*)   # a :name parameter
      | %
      | \?""",
    re.S | re.X,
)


@lru_cache(maxsize=4096)
def convert_sql(sql: str, positional: bool = False) -> tuple[str, tuple[tuple[str, str], ...]]:
    """`:name` -> `%(name)s` (and `?` -> `%s` when the parameters are a sequence), `%` -> `%%`. Text inside
    string literals, quoted names and comments is kept as it is, apart from doubling `%`.

    A name used more than once gets a placeholder per use (`%(name__2)s`, ...), returned as (copy, name) pairs:
    psycopg would send one parameter for all of them, and Postgres refuses a string parameter that is compared
    with a TEXT column in one place and a CITEXT column in another ("inconsistent types deduced")."""
    seen: dict[str, int] = {}
    copies: list[tuple[str, str]] = []

    def replace(m: re.Match) -> str:
        token = m.group(0)
        name = m.group(1)
        if name is not None:
            seen[name] = seen.get(name, 0) + 1
            if seen[name] == 1:
                return "%(" + name + ")s"
            copy = name + "__" + str(seen[name])
            copies.append((copy, name))
            return "%(" + copy + ")s"
        if token == "%":
            return "%%"
        if token == "?":
            return "%s" if positional else "?"
        return token.replace("%", "%%")

    return _TOKENS.sub(replace, sql), tuple(copies)


def _bind(sql: str, params: Any) -> tuple[str, Any]:
    if params is None:
        return convert_sql(sql)[0], {}
    if isinstance(params, Mapping):
        query, copies = convert_sql(sql)
        if copies:
            params = dict(params)
            for copy, name in copies:
                params[copy] = params[name]
        return query, params
    if isinstance(params, Sequence) and not isinstance(params, (str, bytes)):
        return convert_sql(sql, True)[0], list(params)
    raise TypeError("SQL parameters must be a dict or a sequence")


class Connection:
    """A psycopg connection with the sqlite3-style surface the services use: execute() with :name
    parameters, in_transaction, close(). `raw` is the psycopg connection (copy, low-level work)."""

    def __init__(self, raw: psycopg.Connection, release: Any = None) -> None:
        self.raw = raw
        self._release = release

    def execute(self, sql: str, params: Any = None) -> psycopg.Cursor:
        query, values = _bind(sql, params)
        return self.raw.execute(query, values)

    @property
    def in_transaction(self) -> bool:
        return self.raw.info.transaction_status != TransactionStatus.IDLE

    @property
    def closed(self) -> bool:
        return self.raw.closed

    def close(self) -> None:
        if self._release is not None:
            release, self._release = self._release, None
            release(self.raw)
            return
        if not self.raw.closed:
            self.raw.close()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# --- connections -----------------------------------------------------------------------------------------

def database_url() -> str:
    url = env_value("DATABASE_URL", "").strip()
    if url == "":
        raise RuntimeError("DATABASE_URL is not set. The server keeps its data in Postgres: "
                           "DATABASE_URL=postgresql://user:password@host:5432/ticket_runner")
    return url


def connect(url: str | None = None) -> Connection:
    """A new autocommit connection (no migration)."""
    raw = psycopg.connect(url or database_url(), autocommit=True, row_factory=dict_row, connect_timeout=10)
    _configure(raw)
    return Connection(raw)


def open_database(url: str | None = None) -> Connection:
    """A connection to the database, migrated once per process (see ensure_migrated)."""
    url = url or database_url()
    db = connect(url)
    try:
        ensure_migrated(db, url)
    except BaseException:
        db.close()
        raise
    return db


# URLs this process has already migrated. Migrating on every request (as the PHP did) is wasted work.
_MIGRATED: set[str] = set()
_MIGRATE_LOCK = threading.Lock()


def ensure_migrated(db: Connection, url: str) -> None:
    if url in _MIGRATED:
        return
    with _MIGRATE_LOCK:
        if url not in _MIGRATED:
            migrate_locked(db)
            _MIGRATED.add(url)


def migrate_locked(db: Connection) -> None:
    """migrate() in one transaction under an advisory lock: two processes starting together (web and worker on
    a fresh install) take turns, and the second finds every table and column there."""
    with transaction(db):
        lock(db, "migrate")
        migrate(db)


def forget_migrations() -> None:
    """The next open_database() migrates again (tests that change the schema behind the app's back)."""
    with _MIGRATE_LOCK:
        _MIGRATED.clear()


# --- the request pool --------------------------------------------------------------------------------------

_POOLS: dict[str, Any] = {}
_POOLS_LOCK = threading.Lock()


def pool_size() -> int:
    try:
        return max(1, int(env_value("DATABASE_POOL_SIZE", "10")))
    except ValueError:
        return 10


def pooled_database(url: str | None = None) -> Connection:
    """A migrated connection from this process's pool (psycopg_pool). close() gives it back; a connection given
    back inside a transaction is rolled back by the pool."""
    from psycopg_pool import ConnectionPool

    url = url or database_url()
    pool = _POOLS.get(url)
    if pool is None:
        with _POOLS_LOCK:
            pool = _POOLS.get(url)
            if pool is None:
                pool = ConnectionPool(
                    url, min_size=1, max_size=pool_size(), open=True, timeout=30, name="ticket-runner",
                    kwargs={"autocommit": True, "row_factory": dict_row, "connect_timeout": 10},
                    configure=_configure,
                    # A connection left from before a database restart is found dead here and replaced.
                    check=ConnectionPool.check_connection,
                )
                _POOLS[url] = pool
    raw = pool.getconn()
    db = Connection(raw, release=pool.putconn)
    try:
        ensure_migrated(db, url)
    except BaseException:
        db.close()
        raise
    return db


def close_pools() -> None:
    """Close every pool (app shutdown, tests)."""
    with _POOLS_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        pool.close()


def memory_db() -> Connection:
    """A fresh, migrated, empty database (tests). The test suite registers how to make one
    (set_scratch_factory); there is no in-memory Postgres."""
    if _SCRATCH_FACTORY is None:
        raise RuntimeError("memory_db() needs a scratch database factory (tests/_pg_fixtures.py sets one).")
    return open_database(_SCRATCH_FACTORY())


_SCRATCH_FACTORY: Any = None


def set_scratch_factory(factory: Any) -> None:
    """factory() returns the URL of a new empty database. Tests only."""
    global _SCRATCH_FACTORY
    _SCRATCH_FACTORY = factory


# --- query helpers ---------------------------------------------------------------------------

def fetch_one(db: Connection, sql: str, params: dict | Iterable | None = None) -> Row | None:
    return db.execute(sql, params).fetchone()


def fetch_all(db: Connection, sql: str, params: dict | Iterable | None = None) -> list[Row]:
    return db.execute(sql, params).fetchall()


def fetch_value(db: Connection, sql: str, params: dict | Iterable | None = None) -> Any:
    row = db.execute(sql, params).fetchone()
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
    """`with transaction(db):` runs BEGIN, then COMMIT, or ROLLBACK on an exception.

    Inside an open transaction it becomes a SAVEPOINT instead, so a caller can run a service's whole change
    in its own transaction (approving a proposal), or run it and roll it back (checking a proposal).
    READ COMMITTED: take lock() / lock_project() or SELECT ... FOR UPDATE where the code reads, decides and
    writes."""

    _depth = 0

    def __init__(self, db: Connection) -> None:
        self.db = db
        self.savepoint = ""

    def __enter__(self) -> Connection:
        if self.db.in_transaction:
            transaction._depth += 1
            self.savepoint = "sp_" + str(transaction._depth)
            self.db.execute("SAVEPOINT " + self.savepoint)
        else:
            self.db.execute("BEGIN")
        return self.db

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self.savepoint != "":
            if exc_type is not None and self.db.in_transaction:
                self.db.execute("ROLLBACK TO SAVEPOINT " + self.savepoint)
            if self.db.in_transaction:
                self.db.execute("RELEASE SAVEPOINT " + self.savepoint)
            return False
        if exc_type is None:
            self.db.execute("COMMIT")
        elif self.db.in_transaction and not self.db.closed:
            self.db.execute("ROLLBACK")
        return False


# --- locks -------------------------------------------------------------------------------------------

def lock_key(*parts: Any) -> int:
    """A stable signed 64-bit advisory lock key for a name like ("project", 7)."""
    name = "ticket-runner:" + ":".join(str(p) for p in parts)
    return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big", signed=True)


def lock(db: Connection, *parts: Any) -> None:
    """pg_advisory_xact_lock on the name: held until the transaction ends. Must run inside transaction()."""
    if not db.in_transaction:
        raise RuntimeError("lock() needs an open transaction")
    db.execute("SELECT pg_advisory_xact_lock(:k)", {"k": lock_key(*parts)})


def lock_project(db: Connection, *project_ids: Any) -> None:
    """The project's handout lock: one transaction at a time hands out its tickets, reviews, merges and drafts
    and moves its tickets between states. Several projects are locked in id order (no deadlock)."""
    for pid in sorted({int(p) for p in project_ids}):
        lock(db, "project", pid)


def try_session_lock(db: Connection, *parts: Any) -> bool:
    """pg_try_advisory_lock: held by this connection until unlock or until it closes (the worker singleton)."""
    return bool(fetch_value(db, "SELECT pg_try_advisory_lock(:k)", {"k": lock_key(*parts)}))


def session_unlock(db: Connection, *parts: Any) -> None:
    db.execute("SELECT pg_advisory_unlock(:k)", {"k": lock_key(*parts)})


# --- schema ----------------------------------------------------------------------------------

def table_columns(db: Connection, table: str) -> set[str]:
    rows = fetch_all(db, """SELECT column_name FROM information_schema.columns
                            WHERE table_schema = current_schema() AND table_name = :t""", {"t": table})
    return {str(r["column_name"]) for r in rows}


def add_missing_columns(db: Connection, table: str, columns: dict[str, str]) -> None:
    """For later schema changes: ADD COLUMN IF NOT EXISTS for each."""
    for name, ddl in columns.items():
        db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {ddl}")


ID = "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"

# Every table, in the order migrate-from-sqlite copies them. Timestamps stay ISO-8601 TEXT, as in SQLite: the
# services compare them as strings. users.login and pr_state.repo are citext (SQLite's COLLATE NOCASE).
TABLES: dict[str, str] = {
    "tickets": f"""(
        id {ID},
        ticket_key TEXT NOT NULL UNIQUE,
        summary TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'todo',
        help_note TEXT NOT NULL DEFAULT '',
        help_steps TEXT NOT NULL DEFAULT '',
        help_reply TEXT NOT NULL DEFAULT '',
        pr_urls TEXT NOT NULL DEFAULT '',
        evidence TEXT NOT NULL DEFAULT '',
        pr_comments TEXT NOT NULL DEFAULT '',
        claim_boost INTEGER NOT NULL DEFAULT 0,
        review_epoch TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        work_item_id TEXT NOT NULL DEFAULT '',
        epic TEXT NOT NULL DEFAULT '',
        phase INTEGER,
        priority TEXT NOT NULL DEFAULT '',
        estimate_days DOUBLE PRECISION,
        depends_on TEXT NOT NULL DEFAULT '',
        sort_order INTEGER,
        queue_order INTEGER,
        spec TEXT NOT NULL DEFAULT '',
        checker_returns INTEGER NOT NULL DEFAULT 0,
        quiet_returns INTEGER NOT NULL DEFAULT 0,
        help_attempts INTEGER NOT NULL DEFAULT 0,
        max_minutes INTEGER,
        bug_of TEXT NOT NULL DEFAULT '',
        project_id BIGINT NOT NULL DEFAULT 0,
        assignee_id BIGINT,
        author_user_id BIGINT,
        claim_user_id BIGINT,
        claim_machine TEXT NOT NULL DEFAULT '',
        claim_agent TEXT NOT NULL DEFAULT '',
        claim_run_id TEXT NOT NULL DEFAULT '',
        lease_expires_at TEXT NOT NULL DEFAULT '',
        reviewer_user_id BIGINT,
        review_run_id TEXT NOT NULL DEFAULT '',
        review_lease_expires_at TEXT NOT NULL DEFAULT '',
        ci_state TEXT NOT NULL DEFAULT '',
        ci_since TEXT NOT NULL DEFAULT '',
        head_sha TEXT NOT NULL DEFAULT '',
        review_rounds INTEGER NOT NULL DEFAULT 0,
        approved_by_user_id BIGINT,
        approved_head_sha TEXT NOT NULL DEFAULT '',
        approved_at TEXT NOT NULL DEFAULT '',
        merge_run_id TEXT NOT NULL DEFAULT '',
        merge_lease_expires_at TEXT NOT NULL DEFAULT '',
        merge_failures INTEGER NOT NULL DEFAULT 0,
        kind TEXT NOT NULL DEFAULT '',
        test_needs TEXT NOT NULL DEFAULT '',
        test_instructions TEXT NOT NULL DEFAULT '',
        human_approval INTEGER NOT NULL DEFAULT 0,
        blocked_from TEXT NOT NULL DEFAULT '',
        owner_wait_note TEXT NOT NULL DEFAULT '',
        owner_wait_notified INTEGER NOT NULL DEFAULT 0,
        help_watch TEXT NOT NULL DEFAULT '',
        help_ready TEXT NOT NULL DEFAULT '',
        help_ready_mailed INTEGER NOT NULL DEFAULT 0
    )""",
    "ticket_seq": """(
        id INTEGER PRIMARY KEY CHECK (id = 1),
        n BIGINT NOT NULL
    )""",
    "attachments": f"""(
        id {ID},
        ticket_key TEXT NOT NULL,
        filename TEXT NOT NULL,
        stored_name TEXT NOT NULL UNIQUE,
        mime TEXT NOT NULL DEFAULT 'application/octet-stream',
        size BIGINT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "epics": """(
        project_id BIGINT NOT NULL DEFAULT 0,
        epic_id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        sort_order INTEGER NOT NULL DEFAULT 0,
        human_approval INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (project_id, epic_id)
    )""",
    "work_item_meta": """(
        project_id BIGINT NOT NULL DEFAULT 0,
        meta_key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (project_id, meta_key)
    )""",
    "projects": f"""(
        id {ID},
        name TEXT NOT NULL,
        directory TEXT NOT NULL DEFAULT '',
        base_branch TEXT NOT NULL DEFAULT 'main',
        checkout_skill TEXT NOT NULL DEFAULT '',
        key_prefix TEXT NOT NULL DEFAULT 'T',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        cypress_directory TEXT NOT NULL DEFAULT '',
        runner_on INTEGER NOT NULL DEFAULT 0,
        auto_approve INTEGER NOT NULL DEFAULT 0,
        parallel INTEGER NOT NULL DEFAULT 1,
        github_repo TEXT NOT NULL DEFAULT '',
        installation_id BIGINT,
        review_threshold INTEGER NOT NULL DEFAULT 3,
        default_branch TEXT NOT NULL DEFAULT '',
        config_sha TEXT NOT NULL DEFAULT '',
        config_json TEXT NOT NULL DEFAULT '',
        config_error TEXT NOT NULL DEFAULT '',
        config_warnings TEXT NOT NULL DEFAULT '',
        config_file_keys TEXT NOT NULL DEFAULT '[]',
        config_checked_at TEXT NOT NULL DEFAULT '',
        knowledge_commit TEXT NOT NULL DEFAULT '',
        knowledge_warnings TEXT NOT NULL DEFAULT '',
        design_skipped INTEGER NOT NULL DEFAULT 0,
        design_request TEXT NOT NULL DEFAULT '',
        human_interview INTEGER NOT NULL DEFAULT 0,
        testing_branch TEXT NOT NULL DEFAULT '',
        public_board INTEGER NOT NULL DEFAULT 0,
        share_code TEXT NOT NULL DEFAULT '',
        agents_direct INTEGER NOT NULL DEFAULT 0,
        codeowners TEXT NOT NULL DEFAULT '',
        knowledge_wanted INTEGER NOT NULL DEFAULT 0,
        knowledge_ticket_added INTEGER NOT NULL DEFAULT 0,
        knowledge_check_pending INTEGER NOT NULL DEFAULT 0,
        hidden INTEGER NOT NULL DEFAULT 0
    )""",
    "project_documents": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        role TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL DEFAULT '',
        sort_order INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )""",
    "project_styles": """(
        project_id BIGINT PRIMARY KEY,
        body TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "drafts": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        requirement_ids TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'queued',
        pid BIGINT NOT NULL DEFAULT 0,
        result TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        created_keys TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "ticket_resources": f"""(
        id {ID},
        ticket_key TEXT NOT NULL,
        pid BIGINT NOT NULL,
        started BIGINT NOT NULL,
        command TEXT NOT NULL DEFAULT '',
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        cleaned_at TEXT NOT NULL DEFAULT ''
    )""",
    "users": f"""(
        id {ID},
        github_id BIGINT UNIQUE,
        login CITEXT NOT NULL UNIQUE,
        name TEXT NOT NULL DEFAULT '',
        avatar_url TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        notify_email TEXT NOT NULL DEFAULT '',
        notify_email_pending TEXT NOT NULL DEFAULT '',
        notify_email_token TEXT NOT NULL DEFAULT '',
        notify_email_sent_at TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT 'user',
        created_at TEXT NOT NULL,
        last_login_at TEXT NOT NULL DEFAULT ''
    )""",
    "project_members": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        role TEXT NOT NULL DEFAULT 'member',
        status TEXT NOT NULL DEFAULT 'pending',
        requested_at TEXT NOT NULL,
        decided_by BIGINT,
        decided_at TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        decision_note TEXT NOT NULL DEFAULT '',
        join_notified_at TEXT NOT NULL DEFAULT '',
        UNIQUE (project_id, user_id)
    )""",
    # services/invitations.py. status: open, accepted, declined or cancelled. github_id is who may use it.
    "project_invitations": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        github_id BIGINT NOT NULL,
        login TEXT NOT NULL,
        avatar_url TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open',
        invited_by BIGINT NOT NULL,
        created_at TEXT NOT NULL,
        decided_by BIGINT,
        decided_at TEXT NOT NULL DEFAULT '',
        notified_at TEXT NOT NULL DEFAULT ''
    )""",
    "api_tokens": f"""(
        id {ID},
        user_id BIGINT NOT NULL,
        machine TEXT NOT NULL DEFAULT '',
        token_hash TEXT NOT NULL UNIQUE,
        prefix TEXT NOT NULL,
        created_at TEXT NOT NULL,
        last_used_at TEXT NOT NULL DEFAULT '',
        last_used_address TEXT NOT NULL DEFAULT '',
        revoked_at TEXT NOT NULL DEFAULT ''
    )""",
    "device_codes": """(
        device_code_hash TEXT PRIMARY KEY,
        user_code TEXT NOT NULL UNIQUE,
        machine TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        approved_user_id BIGINT,
        token_issued INTEGER NOT NULL DEFAULT 0
    )""",
    "project_skill_cache": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        path TEXT NOT NULL,
        sha TEXT NOT NULL DEFAULT '',
        size BIGINT NOT NULL DEFAULT 0,
        content TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'always',
        fetched_at TEXT NOT NULL,
        UNIQUE (project_id, path)
    )""",
    # The design page ticket-runner.yml names (design:, default docs/design.html), read from the base branch like the
    # skills. No row: the repository has no such file (or it was never read).
    # Knowledge pages under ticket-runner.yml knowledge: (default docs/knowledge/), read from the base branch
    # like the skills. README.md sets the list order and titles when it is there.
    "project_knowledge_cache": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        path TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        sha TEXT NOT NULL DEFAULT '',
        size BIGINT NOT NULL DEFAULT 0,
        content TEXT NOT NULL DEFAULT '',
        fetched_at TEXT NOT NULL,
        UNIQUE (project_id, path)
    )""",
    "project_design_cache": """(
        project_id BIGINT PRIMARY KEY,
        path TEXT NOT NULL,
        sha TEXT NOT NULL DEFAULT '',
        size BIGINT NOT NULL DEFAULT 0,
        content TEXT NOT NULL DEFAULT '',
        fetched_at TEXT NOT NULL
    )""",
    "github_deliveries": """(
        delivery_id TEXT PRIMARY KEY,
        event TEXT NOT NULL DEFAULT '',
        received_at TEXT NOT NULL
    )""",
    "pr_state": """(
        repo CITEXT NOT NULL,
        number BIGINT NOT NULL,
        head_ref TEXT NOT NULL DEFAULT '',
        head_sha TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT '',
        merged INTEGER NOT NULL DEFAULT 0,
        mergeable INTEGER,
        author_login TEXT NOT NULL DEFAULT '',
        reviews TEXT NOT NULL DEFAULT '{}',
        checks TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL,
        comments TEXT NOT NULL DEFAULT '[]',
        gh_updated_at TEXT NOT NULL DEFAULT '',
        mergeable_state TEXT NOT NULL DEFAULT '',
        review_decision TEXT NOT NULL DEFAULT '',
        requested_reviewers TEXT NOT NULL DEFAULT '[]',
        files TEXT NOT NULL DEFAULT '[]',
        reread_soon INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (repo, number)
    )""",
    "change_requests": f"""(
        id {ID},
        project_id BIGINT NOT NULL,
        kind TEXT NOT NULL,
        target_key TEXT NOT NULL DEFAULT '',
        payload TEXT NOT NULL DEFAULT '{{}}',
        base_updated_at TEXT NOT NULL DEFAULT '',
        base_hash TEXT NOT NULL DEFAULT '',
        files TEXT NOT NULL DEFAULT '[]',
        proposed_by_user_id BIGINT NOT NULL,
        via TEXT NOT NULL DEFAULT 'web',
        from_ticket TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        decided_by BIGINT,
        decided_at TEXT NOT NULL DEFAULT '',
        decision_note TEXT NOT NULL DEFAULT '',
        result TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "events": f"""(
        id {ID},
        project_id BIGINT NOT NULL DEFAULT 0,
        ticket_key TEXT NOT NULL DEFAULT '',
        user_id BIGINT,
        kind TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '{{}}',
        created_at TEXT NOT NULL
    )""",
    # seq is SQLite's rowid: the insertion order, the tie-break of "the latest run".
    "job_runs": """(
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        project_id BIGINT NOT NULL,
        ticket_key TEXT NOT NULL DEFAULT '',
        draft_id BIGINT,
        user_id BIGINT NOT NULL,
        machine TEXT NOT NULL DEFAULT '',
        agent TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL,
        ended_at TEXT NOT NULL DEFAULT '',
        last_heartbeat TEXT NOT NULL DEFAULT '',
        lease_expires_at TEXT NOT NULL DEFAULT '',
        outcome TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        input_tokens BIGINT NOT NULL DEFAULT 0,
        output_tokens BIGINT NOT NULL DEFAULT 0,
        cache_read_tokens BIGINT NOT NULL DEFAULT 0,
        cache_write_tokens BIGINT NOT NULL DEFAULT 0,
        cost_usd DOUBLE PRECISION,
        usage_source TEXT NOT NULL DEFAULT 'unavailable',
        mergeable_unknown INTEGER NOT NULL DEFAULT 0,
        seq BIGINT GENERATED BY DEFAULT AS IDENTITY UNIQUE,
        lease_seconds INTEGER NOT NULL DEFAULT 0,
        github_token_at TEXT NOT NULL DEFAULT '',
        github_token_app INTEGER NOT NULL DEFAULT 0
    )""",
    # Token budgets per project: the most tokens a user wants their agents to spend on one project per day, week
    # or month (soft: trun and next_job stop handing out new jobs once it is reached). max_tokens NULL means no limit.
    "user_budgets": """(
        user_id BIGINT NOT NULL,
        project_id BIGINT NOT NULL,
        max_tokens BIGINT,
        period TEXT NOT NULL DEFAULT 'week',
        timezone TEXT NOT NULL DEFAULT 'UTC',
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (user_id, project_id)
    )""",
    # services/presence.py: each trun loop, as of its last call (a job request or a heartbeat).
    "agent_presence": """(
        user_id BIGINT NOT NULL,
        machine TEXT NOT NULL,
        agent TEXT NOT NULL,
        project_id BIGINT NOT NULL DEFAULT 0,
        state TEXT NOT NULL DEFAULT 'ready',
        can TEXT NOT NULL DEFAULT '',
        limit_until TEXT NOT NULL DEFAULT '',
        last_seen TEXT NOT NULL,
        PRIMARY KEY (user_id, machine, agent)
    )""",
    # What the worker last sent about blocked tickets, so a restart does not send it again.
    "blocked_alerts": """(
        project_id BIGINT PRIMARY KEY,
        sent_at TEXT NOT NULL DEFAULT '',
        armed INTEGER NOT NULL DEFAULT 1
    )""",
}

INDEXES = (
    "CREATE INDEX IF NOT EXISTS tickets_project_status ON tickets (project_id, status)",
    "CREATE INDEX IF NOT EXISTS change_requests_project ON change_requests (project_id, status)",
    "CREATE INDEX IF NOT EXISTS change_requests_user ON change_requests (proposed_by_user_id, status)",
    "CREATE INDEX IF NOT EXISTS events_ticket ON events (ticket_key, id)",
    "CREATE INDEX IF NOT EXISTS pr_state_sha ON pr_state (repo, head_sha)",
    "CREATE INDEX IF NOT EXISTS project_members_user ON project_members (user_id, status)",
    """CREATE UNIQUE INDEX IF NOT EXISTS project_invitations_open ON project_invitations (project_id, github_id)
       WHERE status = 'open'""",
    "CREATE INDEX IF NOT EXISTS project_invitations_person ON project_invitations (github_id, status)",
    "CREATE INDEX IF NOT EXISTS job_runs_open ON job_runs (ended_at, lease_expires_at)",
    "CREATE INDEX IF NOT EXISTS job_runs_user ON job_runs (user_id, ended_at)",
    "CREATE INDEX IF NOT EXISTS job_runs_ticket ON job_runs (ticket_key)",
    # budget_status sums one user's runs in one project by started_at on every next_job.
    "CREATE INDEX IF NOT EXISTS job_runs_user_started ON job_runs (user_id, started_at)",
    "CREATE INDEX IF NOT EXISTS job_runs_user_project_started ON job_runs (user_id, project_id, started_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS projects_share_code ON projects (share_code) WHERE share_code <> ''",
)


def _user_budgets_pk(db: Connection) -> list[str]:
    rows = fetch_all(db, """SELECT a.attname AS name
                            FROM pg_index i
                            JOIN pg_class t ON t.oid = i.indrelid
                            JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, n) ON true
                            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
                            WHERE t.relname = 'user_budgets' AND i.indisprimary
                            ORDER BY n""")
    return [str(r["name"]) for r in rows]


def _migrate_user_budgets_per_project(db: Connection) -> None:
    """user_id-only budgets become one row per approved project membership.

    Looks at the primary key, not only at whether project_id exists: the generic ADD COLUMN step used to
    add project_id first, which left PRIMARY KEY (user_id) on an empty table (saving a budget then failed)
    and could not run at all when the table already had rows. A database that already recorded a later
    schema_version is still repaired."""
    cols = {str(r["column_name"]) for r in fetch_all(db, """SELECT column_name FROM information_schema.columns
                                                              WHERE table_schema = current_schema()
                                                                AND table_name = 'user_budgets'""")}
    if not cols:
        return
    if "project_id" in cols and _user_budgets_pk(db) == ["user_id", "project_id"]:
        return
    if "project_id" not in cols:
        db.execute("ALTER TABLE user_budgets ADD COLUMN IF NOT EXISTS project_id BIGINT")
    db.execute("ALTER TABLE user_budgets DROP CONSTRAINT IF EXISTS user_budgets_pkey")
    for row in fetch_all(db, """SELECT user_id, max_tokens, period, timezone, updated_at FROM user_budgets
                               WHERE project_id IS NULL"""):
        uid = int(row["user_id"])
        members = fetch_all(db, """SELECT project_id FROM project_members
                                   WHERE user_id = :u AND status = 'approved'""", {"u": uid})
        if not members:
            db.execute("DELETE FROM user_budgets WHERE user_id = :u", {"u": uid})
            continue
        pids = [int(m["project_id"]) for m in members]
        params = {**row, "u": uid}
        db.execute("""UPDATE user_budgets SET project_id = :p WHERE user_id = :u AND project_id IS NULL""",
                   {**params, "p": pids[0]})
        for pid in pids[1:]:
            db.execute("""INSERT INTO user_budgets (user_id, project_id, max_tokens, period, timezone, updated_at)
                          VALUES (:u, :p, :max_tokens, :period, :timezone, :updated_at)""", {**params, "p": pid})
    db.execute("DELETE FROM user_budgets WHERE project_id IS NULL")
    db.execute("ALTER TABLE user_budgets ALTER COLUMN project_id SET NOT NULL")
    if _user_budgets_pk(db) != ["user_id", "project_id"]:
        db.execute("ALTER TABLE user_budgets ADD PRIMARY KEY (user_id, project_id)")


_CONSTRAINT = re.compile(r"(PRIMARY KEY|UNIQUE|CHECK|FOREIGN KEY|CONSTRAINT)\b", re.I)


def _column_defs(ddl: str) -> dict[str, str]:
    """{column: its definition} from a TABLES entry (one column per line; table constraints skipped)."""
    out: dict[str, str] = {}
    for line in ddl.strip()[1:-1].splitlines():
        line = line.strip().rstrip(",")
        if line == "" or _CONSTRAINT.match(line):
            continue
        name, _, definition = line.partition(" ")
        out[name] = definition
    return out


def migrate(db: Connection) -> None:
    """Create what is missing: a missing table, or a missing column of an existing table (ADD COLUMN, so a column
    added to TABLES later needs a DEFAULT or must be nullable). Idempotent; migrate_locked() runs it under the
    migrate lock."""
    from .config import now_iso

    db.execute("CREATE EXTENSION IF NOT EXISTS citext")
    db.execute("""CREATE TABLE IF NOT EXISTS schema_version (id INTEGER PRIMARY KEY CHECK (id = 1),
                  version INTEGER NOT NULL, updated_at TEXT NOT NULL)""")
    have: dict[str, set[str]] = {}
    for r in fetch_all(db, """SELECT table_name, column_name FROM information_schema.columns
                              WHERE table_schema = current_schema()"""):
        have.setdefault(str(r["table_name"]), set()).add(str(r["column_name"]))
    for table, ddl in TABLES.items():
        if table not in have:
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} {ddl}")
            continue
        for name, definition in _column_defs(ddl).items():
            if name not in have[table]:
                # project_id is added by the per-project repair: ADD COLUMN ... NOT NULL fails when the
                # old table still has one row per user, and adding it here skipped that repair.
                if table == "user_budgets" and name == "project_id":
                    continue
                db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {definition}")
    for statement in INDEXES:
        db.execute(statement)
    # Always inspect the primary key: a database can already be past version 2 and still have
    # PRIMARY KEY (user_id), which makes saving a per-project budget fail.
    _migrate_user_budgets_per_project(db)
    db.execute("""INSERT INTO schema_version (id, version, updated_at) VALUES (1, :v, :now)
                  ON CONFLICT (id) DO UPDATE SET version = excluded.version, updated_at = excluded.updated_at
                  WHERE schema_version.version <> excluded.version""", {"v": SCHEMA_VERSION, "now": now_iso()})
