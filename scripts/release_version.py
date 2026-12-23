#!/usr/bin/env python3
"""The versions a merge to main releases, worked out from git. Nothing is committed or pushed to main.

`version` in a pyproject.toml is the starting point x.y.z. Every merge (or direct commit) on main since that line
last changed, and which touched the paths below, adds one to z:

    app  backend/pyproject.toml   anything that goes into the Docker image, the CLI included
    cli  cli/pyproject.toml       cli/ only, so trun updates itself only when it changed

To release a new minor or major version, change the `version` line in a pull request: that merge releases exactly
that version, and the next ones count from it.

    python3 scripts/release_version.py           # prints app=x.y.z and cli=x.y.z
    python3 scripts/release_version.py --write   # and writes them into the files (the image build does)
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PARTS = {
    "app": ("backend/pyproject.toml", ["backend", "frontend", "docs", "templates", "deploy", "cli", ".dockerignore"]),
    "cli": ("cli/pyproject.toml", ["cli"]),
}
VERSION_LINE = re.compile(r'(?m)^(version\s*=\s*")(\d+)\.(\d+)\.(\d+)(")')


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError("git " + args[0] + " failed: " + done.stderr.strip())
    return done.stdout.strip()


def release_version(root: Path, part: str) -> str:
    file, paths = PARTS[part]
    if _git(root, "rev-parse", "--is-shallow-repository") == "true":
        raise RuntimeError("the whole git history is needed (actions/checkout with fetch-depth: 0)")
    match = VERSION_LINE.search((root / file).read_text(encoding="utf-8"))
    if match is None:
        raise RuntimeError(f"no x.y.z version line in {file}")
    # --first-parent: main's own steps. A merged pull request is one, however many commits it has.
    since = _git(root, "log", "-m", "--first-parent", "-1", "--format=%H", "-G^version *=", "HEAD", "--", file)
    count = _git(root, "rev-list", "--count", "--first-parent", f"{since}..HEAD" if since else "HEAD", "--", *paths)
    return f"{match.group(2)}.{match.group(3)}.{int(match.group(4)) + int(count)}"


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    versions = {part: release_version(root, part) for part in PARTS}  # both before either file is written
    for part, version in versions.items():
        print(f"{part}={version}")
        if "--write" in sys.argv[1:]:
            path = root / PARTS[part][0]
            text = path.read_text(encoding="utf-8")
            path.write_text(VERSION_LINE.sub(lambda m: m.group(1) + version + m.group(5), text, count=1), encoding="utf-8")


if __name__ == "__main__":
    main()
