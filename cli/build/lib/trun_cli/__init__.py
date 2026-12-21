"""trun: the agent-side CLI of ticket-runner.

It signs in to a ticket-runner server (device flow), takes jobs (implement, review, merge, draft), runs the
person's own coding agent on them in a fresh clone, streams the chat, measures the token usage and reports.
The GitHub token stays on this machine: no request to the server can carry it.
"""

import re as _re
from pathlib import Path as _Path


def _version() -> str:
    """cli/pyproject.toml's version (the pre-push hook bumps it). A source checkout reads the pyproject beside the
    package, so an editable install shows the bumped version; an installed wheel reads its metadata."""
    try:
        text = (_Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        match = _re.search(r'(?m)^name\s*=\s*"trun"[\s\S]*?^version\s*=\s*"([^"]+)"', text)
        if match:
            return match.group(1)
    except OSError:
        pass
    try:
        from importlib.metadata import version

        return version("trun")
    except Exception:  # noqa: BLE001 - not installed
        return "0.0.0"


__version__ = _version()
