#!/usr/bin/env python3
"""The versions a merge to main releases, worked out from git. Nothing is committed or pushed to main.

`version` in a pyproject.toml is the starting point x.y.z. Every merge (or direct commit) on main since that line
last changed, and which touched the paths below, adds one to z:

    app  backend/pyproject.toml   anything that goes into the Docker image, the CLI included
    cli  cli/pyproject.toml       cli/ only, so trun updates itself only when it changed

To release a new minor or major version, change the `version` line in a pull request: that merge releases exactly
that version, and the next ones count from it. Only ever set it higher than the last release.

Every release is tagged (v0.1.10 for the app, cli-v0.1.7 for the CLI). --check refuses a version that is lower
than the latest tag, or that was already released with other content.

    python3 scripts/release_version.py           # prints app=x.y.z and cli=x.y.z
    python3 scripts/release_version.py --write   # and writes them into the files (the image build does)
    python3 scripts/release_version.py --check   # and stops when a version must not be released
    python3 scripts/release_version.py --tags    # prints only the tags this commit still needs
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
TAG = {"app": "v", "cli": "cli-v"}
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


def _tags(root: Path, part: str) -> dict[tuple[int, ...], str]:
    pattern = re.compile(re.escape(TAG[part]) + r"(\d+)\.(\d+)\.(\d+)")
    found = ((pattern.fullmatch(name), name) for name in _git(root, "tag", "--list").splitlines())
    return {tuple(int(n) for n in m.groups()): name for m, name in found if m}


def problem(root: Path, part: str, version: str) -> str:
    """Why this version must not be released, or ""."""
    file, paths = PARTS[part]
    tags = _tags(root, part)
    number = tuple(int(n) for n in version.split("."))
    fix = f"Set `version` in {file} higher than that in a pull request."
    if tags and number < max(tags):
        return f"{part} {version} is lower than the latest release, {tags[max(tags)]}. {fix}"
    # The same version again is fine for a repeated build, or when nothing it covers changed since.
    if number in tags and _git(root, "diff", "--name-only", tags[number], "HEAD", "--", *paths):
        return f"{part} {version} was already released with other content, as {tags[number]}. {fix}"
    return ""


def source_date_epoch(root: Path) -> str:
    """The commit time, used as SOURCE_DATE_EPOCH so two wheel builds of this commit match."""
    stamp = _git(root, "log", "-1", "--format=%ct")
    if not stamp.isdigit():
        raise RuntimeError("git log did not print a commit timestamp")
    return stamp


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    versions = {part: release_version(root, part) for part in PARTS}  # both before either file is written
    if "--tags" in sys.argv[1:]:
        for part, version in versions.items():
            if tuple(int(n) for n in version.split(".")) not in _tags(root, part):
                print(TAG[part] + version)
        return
    if "--check" in sys.argv[1:]:
        problems = [p for part, version in versions.items() if (p := problem(root, part, version))]
        if problems:
            sys.exit("\n".join(problems))
    for part, version in versions.items():
        print(f"{part}={version}")
        if "--write" in sys.argv[1:]:
            path = root / PARTS[part][0]
            text = path.read_text(encoding="utf-8")
            path.write_text(VERSION_LINE.sub(lambda m: m.group(1) + version + m.group(5), text, count=1), encoding="utf-8")
    # The image build has no git history: the CLI wheel reads this file for SOURCE_DATE_EPOCH.
    if "--write" in sys.argv[1:]:
        (root / "cli" / "SOURCE_DATE_EPOCH").write_text(source_date_epoch(root) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
