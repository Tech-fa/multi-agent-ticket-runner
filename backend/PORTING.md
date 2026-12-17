# Porting the PHP app to Python: conventions

Phase 1 of the plan is a port with the **same behaviour**. The goal is parity, not a redesign. Each PHP file
`src/<name>.php` becomes `backend/ticket_runner/services/<name>.py`. Its tests in `tests/run.php`
become `backend/tests/test_<name>.py`.

## Rules

- **Same function names** (they are already snake_case) and the same arguments, in the same order. A PHP
  `PDO $db` argument becomes `db: Connection` (`ticket_runner.db.Connection`, see "Database" below). Keep the PHP doc comments as Python docstrings or
  comments, shortened where that is easy.
- **Same SQL.** Use `db.execute(sql, {"name": value})` with `:name` placeholders, the same as PDO. Rows are
  dicts (see `ticket_runner/db.py`). Use the helpers there: `fetch_one`, `fetch_all`, `fetch_value`,
  `sql_int_in`, and `transaction(db)` for `BEGIN` ... `COMMIT`/`ROLLBACK`. The connection autocommits. In SQL,
  write string literals with single quotes (`''`, not `""`). The SQL runs on Postgres: see "Database".
- The schema lives only in `ticket_runner/db.py` (`migrate`). Do not add `CREATE TABLE` anywhere else.
- **Exceptions:** `InvalidArgumentException` → `ValueError` (the message text stays the same: the UI shows
  it). `RuntimeException` → `RuntimeError`. Keep the messages word for word.
- **Env and paths:** `ticket_runner.config`: `env_value(key, default)`, `app_root()`, `now_iso()` (=
  `gmdate('c')`). `getenv('X')` → `os.environ.get('X', '')`.
- **Processes:** `subprocess.run([...], capture_output=True, text=True, timeout=...)` with an argument list.
  Do not use `shell=True`, except where the PHP builds a command line that is itself the thing being tested
  (for example the detached agent shell line). Keep that one a string and quote it with `shlex.quote`
  where PHP used `escapeshellarg`.
- **Regex:** PHP `/\A...\z/` → `re.fullmatch` (or `\A...\Z`). Mind PHP `preg_*` modifiers such as `u`
  and `i`.
- **PHP quirks to keep:** `(int)` on non-numeric strings gives 0. `trim()` trims `" \t\n\r\0\x0B"`.
  `strlen` counts bytes, but `mb_strlen` counts characters (use `len(s.encode())` vs `len(s)`).
  `json_encode` escapes `/` and non-ASCII unless flags say otherwise: when the stored JSON text matters
  (it is compared or shown), match the flags the PHP used (`JSON_UNESCAPED_SLASHES` etc.).
- Cross-module calls import from the sibling module (`from .tickets import load_ticket`). If that causes a
  cycle, import inside the function.
- Web-only helpers (`e()`, `csrf_*`, `project_input()`, rendering HTML) are **not** ported. The API and SPA
  replace them.
- Type hints on public functions. No classes unless the PHP had a real need. Plain functions are fine.

## Tests

- pytest, one file per module, `def test_<snake_name_of_the_php_test>()`. Port every `check(...)` of the
  tests that cover your modules. Use `ticket_runner.db.memory_db()` in place of `memory_db()`: a new, empty,
  migrated Postgres database (not in memory any more), separate from every other one.
- No network, no `gh`, no `agent`. Where the PHP test injects a callable (lookups, http), do the same.
  Real `git` in a `tmp_path` is fine, as the PHP tests did.
- Run: `cd backend && .venv/bin/python -m pytest -q`. The suite needs Postgres: `TEST_DATABASE_URL` (a server
  where the user may `CREATE DATABASE`, e.g. `postgresql://postgres:pw@127.0.0.1:5432/postgres`), else it
  starts a throwaway `postgres:16` container with `docker run` and removes it at the end
  (`tests/_pg_fixtures.py`). Every test gets its own database (`DATABASE_URL`), cloned from a migrated template;
  `pg_database` is the fixture, `_pg_fixtures.new_database()` makes another.

## Process model (runner.py, worker.py, cli.py)

- No background loop is started from a web request. `ticket-runner worker` (ticket_runner/worker.py) is one
  long-running process, meant for systemd with `Restart=on-failure`. It ticks `run_once` over the started
  projects every `RUNNER_INTERVAL_SECONDS` and runs the unstick duties (`recover_stuck_runner`) every
  `UNSTICK_INTERVAL_SECONDS` (300). It writes its pid to `RUNNER_PID_PATH` and a heartbeat to
  `RUNNER_BEAT_PATH`, holds a session-level Postgres advisory lock so only one runs per database, and exits on SIGTERM/SIGINT after stopping
  the agents. On start it turns every project off and stops agents left from before (was
  `begin_server_session`).
- Start/Stop on a project only flips `projects.runner_on` (0 off, 1 on, 2 stopping).
- Agents run `ticket-runner report|pr|resource` (config `cli_command`, see `config.cli_command()`;
  `TICKET_RUNNER_CLI` overrides it) instead of `php bin/*.php`.
- Tests: `tests/conftest.py` puts the app root in a temp folder for every test.

## Database

The server keeps its data in Postgres (`DATABASE_URL`, required); there is no SQLite mode. The PHP app's
`data/tickets.sqlite` (or a SQLite-era Python server's file) is copied over once with
`ticket-runner migrate-from-sqlite PATH [--force]` (`ticket_runner/sqlite_legacy.py`: it backs the file up to a
temp folder, runs the old SQLite migrate on that copy, then COPYs every table in one transaction, ids kept,
identity sequences reset; a target with rows is refused without `--force`).

- **Driver:** psycopg 3. `ticket_runner.db.Connection` wraps the psycopg connection: `db.execute(sql, params)`
  takes `:name` parameters and converts them to `%(name)s` (string literals, quoted names, comments, `::`
  casts and `:=` are left alone; `%` is doubled; a name used twice gets a placeholder per use). Rows are dicts.
  Booleans are bound and read as 0/1 and integral NUMERIC (`SUM` over BIGINT) comes back as int, so values
  look like SQLite's. `db.raw` is the psycopg connection (COPY).
- **Connections:** the API takes one connection per request from a `psycopg_pool` pool (`pooled_database()`,
  `DATABASE_POOL_SIZE`, default 10); the worker and the CLI commands open their own (`open_database()`). The
  first connection of a process migrates the database.
- **Schema:** `migrate()` in `db.py` (the `TABLES` dict) creates a missing table and adds a missing column
  (`ADD COLUMN`: a new column needs a default or must be nullable), under `pg_advisory_xact_lock`, once per
  process; `schema_version` records the version. Ids are `BIGINT GENERATED BY DEFAULT AS IDENTITY` (by
  default, so the copy keeps them). Token and size columns are BIGINT. `users.login` and `pr_state.repo` are
  `citext` (SQLite's `COLLATE NOCASE`: equal in any case, also in the unique keys). Timestamps stay ISO-8601
  TEXT, compared as strings, as before. `job_runs.seq` stands in for SQLite's `rowid` (insertion order).
- **SQL that differs from SQLite:** `RETURNING id` instead of `lastrowid`; `ON CONFLICT ... DO NOTHING` instead
  of `INSERT OR IGNORE`; `lower(x)` instead of `COLLATE NOCASE` in an `ORDER BY`; no bare columns beside an
  aggregate; with `SELECT DISTINCT` the `ORDER BY` terms must be selected; a failed statement aborts the
  whole transaction (roll back to a savepoint, which `transaction()` does for a nested block).
- **Transactions and locks:** READ COMMITTED. `transaction(db)` is `BEGIN`/`COMMIT`, a `SAVEPOINT` when
  nested. Without SQLite's single write lock, code that reads, decides and writes takes a lock first:
  `lock_project(db, *ids)` (`pg_advisory_xact_lock` per project, several in id order) for anything that hands
  out or moves a project's work (`claim_next_ticket`, `next_job`, lease expiry, reports, the CI gate, proposal
  approval, draft acceptance, imports, the requirement catalogue), `lock(db, name...)` for other shared state
  (sign-ins, memberships, device codes), and `SELECT ... FOR UPDATE` for one row (`pr_state_row(...,
  for_update=True)`, the run's ticket). Take a project lock before any row lock. Keep the conditional UPDATEs
  (`WHERE status = ... AND claim_run_id = ...`) as they are: they are the second line of defence.
- **Collation:** create the database with UTF-8 and the C collation (`--locale=C`; compose and the tests do), so
  text sorts bytewise as it did in SQLite.

