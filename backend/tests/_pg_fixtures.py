"""Postgres for the tests: every test gets its own new database, cloned from a migrated template.

TEST_DATABASE_URL points at a server where the user may CREATE DATABASE (CI sets it to its postgres service).
Without it, a throwaway postgres:16 container is started with `docker run` on a random port and removed when the
session ends. Inside a trun job (TRUN_WORKSPACE) every run of the job shares one container, labelled with the
workspace, and trun removes it after the job: agents' test runs are often stopped half way, before they could
remove their own. The databases are created with the C collation and UTF-8, as deploy/ recommends.

pg_database (function scope) sets DATABASE_URL to a new database and drops it after the test (in the background).
new_database() makes another one, and db.memory_db() uses it too, so every memory_db() is empty and separate.
"""

from __future__ import annotations

import atexit
import hashlib
import itertools
import os
import queue
import subprocess
import threading
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from ticket_runner import db as dbmod

IMAGE = "postgres:16"
_RUN = uuid.uuid4().hex[:8]
_WORKSPACE = os.environ.get("TRUN_WORKSPACE", "").strip()  # read now: the CLI's tests unset it
_PID_LABEL = "trun.test-pid"
_counter = itertools.count(1)
_state: dict = {"admin_url": None, "container": None, "template": None, "dropper": None}
_created_this_test: list[str] = []


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/" + name, parts.query, parts.fragment))


def _start_container() -> str:
    if _WORKSPACE:
        name = "trun-test-pg-" + hashlib.sha256(_WORKSPACE.encode()).hexdigest()[:8]
        label = "trun.workspace=" + _WORKSPACE
    else:
        _remove_abandoned()
        name = "trun-test-pg-" + _RUN
        label = f"{_PID_LABEL}={os.getpid()}"
    done = subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "--label", label, "-e", "POSTGRES_PASSWORD=test",
         "-e", "POSTGRES_INITDB_ARGS=--encoding=UTF8 --locale=C", "-p", "127.0.0.1::5432",
         # The data on a tmpfs: faster, and no anonymous volume is left behind.
         "--mount", "type=tmpfs,destination=/var/lib/postgresql/data", IMAGE,
         "-c", "fsync=off", "-c", "synchronous_commit=off", "-c", "full_page_writes=off", "-c", "max_connections=300"],
        capture_output=True, text=True,
    )
    if done.returncode != 0 and not (_WORKSPACE and "already in use" in done.stderr):
        raise RuntimeError("Could not start the test Postgres: " + done.stderr.strip())
    if not _WORKSPACE:  # the job's shared container is trun's to remove
        _state["container"] = name
        atexit.register(_stop_container)
    port = ""
    for _ in range(100):
        out = subprocess.run(["docker", "port", name, "5432/tcp"], capture_output=True, text=True).stdout.strip()
        if out:
            port = out.splitlines()[0].rsplit(":", 1)[1]
            break
        time.sleep(0.1)
    url = f"postgresql://postgres:test@127.0.0.1:{port}/postgres"
    deadline = time.time() + 90
    while True:
        try:
            psycopg.connect(url, connect_timeout=2).close()
            return url
        except psycopg.OperationalError:
            if time.time() > deadline:
                raise
            time.sleep(0.3)


def _remove_abandoned() -> None:
    """Remove the containers of test runs that were killed before they could do it themselves."""
    done = subprocess.run(["docker", "ps", "-a", "--filter", "label=" + _PID_LABEL,
                           "--format", '{{.ID}} {{.Label "' + _PID_LABEL + '"}}'], capture_output=True, text=True)
    for line in done.stdout.splitlines():
        container, _, pid = line.partition(" ")
        if not pid.isdigit():
            continue
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            subprocess.run(["docker", "rm", "-f", "-v", container], capture_output=True)
        except PermissionError:
            pass


def _stop_container() -> None:
    name = _state.get("container")
    if name:
        _state["container"] = None
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


def _admin() -> psycopg.Connection:
    return psycopg.connect(_state["admin_url"], autocommit=True)


def _create(name: str, template: str | None) -> None:
    with _admin() as a:
        if template:
            a.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
        else:
            a.execute(f"""CREATE DATABASE "{name}" TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'""")


def _dropper() -> None:
    """Drops finished tests' databases in the background (DROP DATABASE takes a while)."""
    jobs: queue.Queue = _state["drops"]
    conn = None
    while True:
        name = jobs.get()
        if name is None:
            break
        try:
            if conn is None or conn.closed:
                conn = _admin()
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        except psycopg.Error:
            conn = None
        finally:
            jobs.task_done()
    if conn is not None:
        conn.close()


def ensure_server() -> str:
    if _state["admin_url"] is None:
        url = os.environ.get("TEST_DATABASE_URL", "").strip()
        _state["admin_url"] = url or _start_container()
        template = f"trun_tpl_{_RUN}"
        _create(template, None)
        conn = dbmod.connect(_with_database(_state["admin_url"], template))
        try:
            dbmod.migrate_locked(conn)
        finally:
            conn.close()
        _state["template"] = template
        _state["drops"] = queue.Queue()
        thread = threading.Thread(target=_dropper, daemon=True)
        thread.start()
        _state["dropper"] = thread
        dbmod.set_scratch_factory(new_database)
    return _state["admin_url"]


def new_database(empty: bool = False) -> str:
    """The URL of a new database: migrated (cloned from the template), or with empty=True not even migrated."""
    ensure_server()
    name = f"trun_{_RUN}_{next(_counter)}"
    _create(name, None if empty else _state["template"])
    _created_this_test.append(name)
    url = _with_database(_state["admin_url"], name)
    if not empty:
        dbmod._MIGRATED.add(url)  # cloned from the migrated template
    return url


def finish_session() -> None:
    if _state["admin_url"] is None:
        return
    if _state.get("container"):
        _stop_container()  # everything goes with it
        return
    _state["drops"].put(_state["template"])
    _state["drops"].put(None)
    _state["dropper"].join(timeout=120)


@pytest.fixture(scope="session")
def pg_server():
    url = ensure_server()
    yield url
    finish_session()


@pytest.fixture
def pg_database(pg_server, monkeypatch):
    """DATABASE_URL is a new migrated database for this test."""
    _created_this_test.clear()
    url = new_database()
    monkeypatch.setenv("DATABASE_URL", url)
    yield url
    dbmod.close_pools()
    for name in _created_this_test:
        _state["drops"].put(name)
    _created_this_test.clear()
