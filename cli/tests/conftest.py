"""Every test gets its own TRUN_HOME, no keychain, and none of a job's environment variables.

The tests that serve the real backend in-process (test_e2e.py, test_requirements_files.py) get a Postgres database
from the backend's fixtures (backend/tests/_pg_fixtures.py: TEST_DATABASE_URL, else a throwaway postgres:16
container), only when they ask for one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

try:
    import ticket_runner  # noqa: F401 - the backend is installed
except ImportError:
    pass
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend" / "tests"))
    from _pg_fixtures import pg_database, pg_server  # noqa: E402,F401 - fixtures


@pytest.fixture(autouse=True)
def trun_home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("trun-home")
    monkeypatch.setenv("TRUN_HOME", str(home))
    monkeypatch.setenv("TRUN_NO_KEYRING", "1")
    for name in ("TRUN_TOKEN", "TRUN_RUN_ID", "TRUN_WORKSPACE", "TRUN_GIT_URL_TEMPLATE", "GH_TOKEN",
                 "TRUN_UPSTREAM_REPO", "UPSTREAM_REPO", "SOURCE_DATE_EPOCH", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                 "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    from trun_cli import client, config

    monkeypatch.setattr(client, "HTTP_FACTORY", None)
    # Existing job tests write outside the workspace (fake gh logs, traces). Sandbox tests turn it back on.
    # A saved identity, so `trun work` and `trun next` take jobs on a machine whose git has none (test_identity.py).
    config.update(sandbox="off", git_identity={"name": "Trun Tests", "email": "trun-tests@example.com"})
    return home
