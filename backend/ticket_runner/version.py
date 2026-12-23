"""The app version: backend/pyproject.toml's `version`, which the image build raises (scripts/release_version.py).

In a source checkout the pyproject next to the package wins, so an editable install shows a changed version without
a reinstall. An installed package (the Docker image) has no pyproject beside it and reads the package metadata.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path


@functools.lru_cache(maxsize=1)
def app_version() -> str:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    try:
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"))
        if match:
            return match.group(1)
    except OSError:
        pass
    try:
        from importlib.metadata import version

        return version("ticket-runner")
    except Exception:  # noqa: BLE001 - not installed
        return "0.0.0"
