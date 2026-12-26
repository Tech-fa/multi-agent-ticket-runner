"""The trun CLI this server expects, and the gate that keeps an older one from taking work.

The image carries the CLI built from the same commit (deploy/Dockerfile puts trun-<version>-py3-none-any.whl in
<TICKET_RUNNER_ROOT>/cli-dist, or TRUN_WHEEL_DIR). Its version is the one the server expects:

- every response says it in X-Trun-Version (and the app's own version in X-Ticket-Runner-Version);
- a request from an older trun (User-Agent trun/<version>) is answered 426 with {reason: "update"}, except the
  calls that finish a job already running (heartbeat, log, usage, release, report, github-token, attachment
  download) and the CLI download itself, so nothing in flight is lost;
- GET /api/cli says the version and GET /api/cli/<file> serves the wheel, which trun installs and restarts on.

With no wheel (a source checkout) nothing is expected and nothing is refused. A trun newer than the server (the
server has not updated yet) is let through.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

WHEEL_RE = re.compile(r"^trun-(\d+(?:\.\d+)*)-py3-none-any\.whl$")
# Calls that finish a job already running: an older trun may still make them.
# github-token renews the job's App token; /api/files is the ticket attachment download;
# log is the chat upload. A new job (POST /api/jobs/next) is still refused.
IN_FLIGHT_RE = re.compile(r"^/api/jobs/[^/]+/(heartbeat|log|usage|release|report|github-token)$")
IN_FLIGHT_FILE_RE = re.compile(r"^/api/files/[0-9]+$")


def wheel_dir() -> Path:
    configured = os.environ.get("TRUN_WHEEL_DIR", "").strip()
    if configured:
        return Path(configured)
    return Path(os.environ.get("TICKET_RUNNER_ROOT", "/app")) / "cli-dist"


def parse_version(text: str) -> tuple[int, ...] | None:
    match = re.match(r"^\s*(\d+(?:\.\d+)*)", text or "")
    return tuple(int(p) for p in match.group(1).split(".")) if match else None


def cli_wheel() -> Path | None:
    """The newest trun wheel the server carries, or None."""
    try:
        found = [(parse_version(m.group(1)), p) for p in wheel_dir().iterdir() if (m := WHEEL_RE.match(p.name))]
    except OSError:
        return None
    found = [(v, p) for v, p in found if v is not None]
    return max(found)[1] if found else None


def expected_cli_version() -> str:
    wheel = cli_wheel()
    match = WHEEL_RE.match(wheel.name) if wheel else None
    return match.group(1) if match else ""


def trun_version_of(user_agent: str) -> str:
    """The version in a `trun/<version>` User-Agent, or "" for anything else (a browser)."""
    match = re.match(r"^trun/(\S+)", user_agent or "")
    return match.group(1) if match else ""


def too_old(client: str, expected: str) -> bool:
    have, want = parse_version(client), parse_version(expected)
    return have is not None and want is not None and have < want


def update_required(path: str, user_agent: str) -> str:
    """The version to update to when this request must be refused, else ""."""
    client = trun_version_of(user_agent)
    if client == "" or not path.startswith("/api/") or path == "/api/health" or path.startswith("/api/cli"):
        return ""
    if IN_FLIGHT_RE.match(path) or IN_FLIGHT_FILE_RE.match(path):
        return ""
    expected = expected_cli_version()
    return expected if too_old(client, expected) else ""
