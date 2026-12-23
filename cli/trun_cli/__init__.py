"""trun: the agent-side CLI of ticket-runner.

It signs in to a ticket-runner server (device flow), takes jobs (implement, review, merge, draft), runs the
person's own coding agent on them in a fresh clone, streams the chat, measures the token usage and reports.
The GitHub token stays on this machine: no request to the server can carry it.
"""

import re as _re
from pathlib import Path as _Path


def _version() -> str:
    """An installed wheel reads its metadata. A source checkout works out the version its commit is released as
    (scripts/release_version.py), so a server does not call an up-to-date checkout too old; without git, the
    version in the pyproject beside the package."""
    try:
        import runpy

        root = _Path(__file__).resolve().parents[2]
        script = root / "scripts" / "release_version.py"
        if script.is_file():
            return str(runpy.run_path(str(script))["release_version"](root, "cli"))
    except Exception:  # noqa: BLE001 - no git, a shallow clone, or not our repository
        pass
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
