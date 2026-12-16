"""Every test runs with the app root in a temp folder, so agent logs, pid files, worktrees and the database
never land in the checkout's data/. docs/, templates/ and the work items file are linked from the checkout,
because the services read them from the app root. A test that needs its own root sets TICKET_RUNNER_ROOT again."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
LINKED = ("docs", "templates", "internal-audit-agent-work-items.json")
CLEARED = (
    "SQLITE_PATH", "RUNNER_PID_PATH", "RUNNER_BEAT_PATH", "RUNNER_LOG_PATH", "UNSTICK_PID_PATH",
    "TICKET_RUNNER_SERVER_PID", "AGENT_BIN", "TICKET_RUNNER_CLI", "RUNNER_INTERVAL_SECONDS", "UNSTICK_INTERVAL_SECONDS",
)


@pytest.fixture(autouse=True)
def app_root_in_tmp(tmp_path_factory, monkeypatch):
    root = tmp_path_factory.mktemp("root")
    for name in LINKED:
        if (CHECKOUT / name).exists():
            os.symlink(CHECKOUT / name, root / name)
    (root / "data" / "agents").mkdir(parents=True)
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(root))
    for name in CLEARED:
        monkeypatch.delenv(name, raising=False)
    return root
