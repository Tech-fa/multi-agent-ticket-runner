# Porting the PHP app to Python: conventions

Phase 1 of the plan is a port with the **same behaviour**. The goal is parity, not a redesign. Each PHP file
`src/<name>.php` becomes `backend/ticket_runner/services/<name>.py`. Its tests in `tests/run.php`
become `backend/tests/test_<name>.py`.

## Rules

- **Same function names** (they are already snake_case) and the same arguments, in the same order. A PHP
  `PDO $db` argument becomes `db: sqlite3.Connection`. Keep the PHP doc comments as Python docstrings or
  comments, shortened where that is easy.
- **Same SQL.** Use `db.execute(sql, {"name": value})` with `:name` placeholders, the same as PDO. Rows are
  dicts (see `ticket_runner/db.py`). Use the helpers there: `fetch_one`, `fetch_all`, `fetch_value`,
  `sql_int_in`, and `transaction(db)` for `BEGIN IMMEDIATE` ... `COMMIT`/`ROLLBACK`. The connection
  autocommits, so a PHP `$db->exec('BEGIN IMMEDIATE')` maps 1:1. In SQL, write string literals with single
  quotes (`''`, not `""`).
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
  tests that cover your modules. Use `ticket_runner.db.memory_db()` in place of `memory_db()`.
- No network, no `gh`, no `agent`. Where the PHP test injects a callable (lookups, http), do the same.
  Real `git` in a `tmp_path` is fine, as the PHP tests did.
- Run: `cd backend && .venv/bin/python -m pytest -q`.

## Process model (runner.py, worker.py, cli.py)

- No background loop is started from a web request. `ticket-runner worker` (ticket_runner/worker.py) is one
  long-running process, meant for systemd with `Restart=on-failure`. It ticks `run_once` over the started
  projects every `RUNNER_INTERVAL_SECONDS` and runs the unstick duties (`recover_stuck_runner`) every
  `UNSTICK_INTERVAL_SECONDS` (300). It writes its pid to `RUNNER_PID_PATH` and a heartbeat to
  `RUNNER_BEAT_PATH`, holds `<pid file>.lock` so only one runs, and exits on SIGTERM/SIGINT after stopping
  the agents. On start it turns every project off and stops agents left from before (was
  `begin_server_session`).
- Start/Stop on a project only flips `projects.runner_on` (0 off, 1 on, 2 stopping).
- Agents run `ticket-runner report|pr|resource` (config `cli_command`, see `config.cli_command()`;
  `TICKET_RUNNER_CLI` overrides it) instead of `php bin/*.php`.
- Tests: `tests/conftest.py` puts the app root in a temp folder for every test.
