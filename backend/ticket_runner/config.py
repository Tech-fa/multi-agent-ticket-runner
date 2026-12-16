"""Environment and paths. Replaces load_env / env_value / app_root from src/bootstrap.php.

The same variable names are read, from the same `.env` in the app root. A real environment
variable wins over the file.
"""

from __future__ import annotations

import os
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path


def app_root() -> str:
    """The ticket-runner root (the folder holding docs/, templates/, data/)."""
    override = os.environ.get("TICKET_RUNNER_ROOT", "")
    if override:
        return override
    return str(Path(__file__).resolve().parents[2])


def load_env(path: str) -> None:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if line == "" or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] in "\"'" and value.endswith(value[0]):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def env_value(key: str, default: str | None = None) -> str:
    """The variable, or the default when missing or empty. No default and missing raises."""
    value = os.environ.get(key, "")
    if value == "":
        if default is None:
            raise RuntimeError("Missing " + key)
        return default
    return value


def boot() -> None:
    load_env(os.path.join(app_root(), ".env"))


def now_iso() -> str:
    """PHP gmdate('c'): 2026-01-01T00:00:00+00:00."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def cli_command() -> str:
    """The absolute command an agent runs for report, pr and resource (bin/*.php before the port).

    TICKET_RUNNER_CLI when set, else the venv's `ticket-runner` script next to this Python, else
    `<python> -m ticket_runner.cli`."""
    override = os.environ.get("TICKET_RUNNER_CLI", "")
    if override != "":
        return override
    script = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "ticket-runner")
    if os.path.isfile(script) and os.access(script, os.X_OK):
        return shlex.quote(script)
    return shlex.quote(os.path.abspath(sys.executable)) + " -m ticket_runner.cli"


def data_dir() -> str:
    """Where runtime data lives (database, logs, attachments, worktrees, pid files). DATA_DIR overrides."""
    override = os.environ.get("DATA_DIR", "")
    return override if override else os.path.join(app_root(), "data")
