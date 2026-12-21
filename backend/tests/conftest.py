"""Every test runs with the app root in a temp folder, so agent logs, pid files and worktrees never land in the
checkout's data/, and with its own new Postgres database (DATABASE_URL, see _pg_fixtures.py). docs/, templates/
and the work items file are linked from the checkout, because the services read them from the app root. A test
that needs its own root sets TICKET_RUNNER_ROOT again."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from _pg_fixtures import pg_database, pg_server  # noqa: F401 - fixtures

CHECKOUT = Path(__file__).resolve().parents[2]
LINKED = ("docs", "templates", "internal-audit-agent-work-items.json")
CLEARED = (
    "RUNNER_PID_PATH", "RUNNER_BEAT_PATH", "RUNNER_LOG_PATH", "UNSTICK_PID_PATH",
    "TICKET_RUNNER_SERVER_PID", "AGENT_BIN", "TICKET_RUNNER_CLI", "RUNNER_INTERVAL_SECONDS", "UNSTICK_INTERVAL_SECONDS",
)


@pytest.fixture(autouse=True)
def app_root_in_tmp(tmp_path_factory, monkeypatch, pg_database):
    root = tmp_path_factory.mktemp("root")
    for name in LINKED:
        if (CHECKOUT / name).exists():
            os.symlink(CHECKOUT / name, root / name)
    (root / "data" / "agents").mkdir(parents=True)
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(root))
    for name in CLEARED:
        monkeypatch.delenv(name, raising=False)
    # GitHub access answers are kept per process (services/repo_access.py): none from another test.
    from ticket_runner.services import repo_access

    repo_access.clear_cache()
    return root
