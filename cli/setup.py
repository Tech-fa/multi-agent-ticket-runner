"""Stamp SOURCE_DATE_EPOCH so `pip wheel` is reproducible across the image and the GitHub release.

The zip timestamps inside a wheel otherwise record the time of the build, so two builds of the same
commit never share a SHA-256. The image build has no git history, so the epoch is taken from, in order:
the environment, cli/SOURCE_DATE_EPOCH (written by scripts/release_version.py --write), the commit time,
or the zip epoch of 1980-01-01.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from setuptools import setup

HERE = Path(__file__).resolve().parent
# zip/wheel timestamps cannot be earlier than 1980-01-01 UTC.
FALLBACK_EPOCH = "315532800"


def source_date_epoch() -> str:
    env = (os.environ.get("SOURCE_DATE_EPOCH") or "").strip()
    if env.isdigit():
        return env
    stamped = HERE / "SOURCE_DATE_EPOCH"
    if stamped.is_file():
        text = stamped.read_text(encoding="utf-8").strip()
        if text.isdigit():
            return text
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%ct"],
            cwd=str(HERE.parent), capture_output=True, text=True, check=False,
        )
        stamp = (out.stdout or "").strip()
        if out.returncode == 0 and stamp.isdigit():
            return stamp
    except OSError:
        pass
    return FALLBACK_EPOCH


os.environ["SOURCE_DATE_EPOCH"] = source_date_epoch()
setup()
