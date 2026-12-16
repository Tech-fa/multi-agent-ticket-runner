"""A job's workspace: ~/.trun/work/<KEY>-<random>/ with

    repo/       the clone (from a per-repository mirror, so it is fast)
    files/      the ticket's attachments, downloaded through the API
    tmp/        the agent's TMPDIR
    brief.md    the brief, with <clone> replaced by repo/'s path
    agent.log   everything the agent printed
    usage.json  the usage measured so far (`trun report` inside the job reads it)
    relay/      `trun report` from inside a `trun work` job hands its request to the running trun here

The clone URL is https://github.com/OWNER/REPO.git, or TRUN_GIT_URL_TEMPLATE (with {repo}, {owner}, {name}),
e.g. file:///tmp/remotes/{owner}/{name}.git in tests.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Iterator

from . import config


class GitError(RuntimeError):
    pass


def clone_url(repo: str) -> str:
    owner, _, name = repo.partition("/")
    template = os.environ.get("TRUN_GIT_URL_TEMPLATE", "") or "https://github.com/{repo}.git"
    return template.format(repo=repo, owner=owner, name=name)


def safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", text) or "job"


def git(args: list[str], cwd: Path | str | None = None, env: dict | None = None, timeout: float = 900,
        check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True,
                          timeout=timeout)
    if check and done.returncode != 0:
        raise GitError("git " + " ".join(args[:3]) + " failed: " + (done.stderr or done.stdout).strip()[-1500:])
    return done


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def refresh_mirror(repo: str, env: dict | None = None) -> Path:
    """~/.trun/mirrors/OWNER__REPO.git: created with `git clone --mirror`, then `git fetch --prune` each time."""
    mirror = config.mirrors_dir() / (safe(repo.replace("/", "__")) + ".git")
    with _locked(mirror):
        if (mirror / "HEAD").is_file():
            git(["fetch", "--prune", "--quiet", "origin"], cwd=mirror, env=env)
        else:
            if mirror.exists():
                shutil.rmtree(mirror, ignore_errors=True)
            git(["clone", "--mirror", "--quiet", clone_url(repo), str(mirror)], env=env)
    return mirror


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.repo = root / "repo"
        self.files = root / "files"
        self.tmp = root / "tmp"
        self.brief = root / "brief.md"
        self.log = root / "agent.log"
        self.usage = root / "usage.json"
        self.relay = root / "relay"

    @classmethod
    def create(cls, key: str) -> "Workspace":
        base = config.work_dir()
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = base / (safe(key) + "-" + secrets.token_hex(3))
        root.mkdir(mode=0o700)
        ws = cls(root)
        for d in (ws.files, ws.tmp, ws.relay):
            d.mkdir(mode=0o700)
        return ws

    @classmethod
    def containing(cls, path: Path) -> "Workspace | None":
        """The workspace a folder is inside (the agent's cwd), or None."""
        base = config.work_dir().resolve()
        try:
            rel = Path(path).resolve().relative_to(base)
        except ValueError:
            return None
        if not rel.parts:
            return None
        root = base / rel.parts[0]
        return cls(root) if root.is_dir() else None

    def clone(self, repo: str, env: dict | None = None) -> None:
        mirror = refresh_mirror(repo, env)
        git(["clone", "--quiet", "--reference-if-able", str(mirror), "--dissociate", clone_url(repo), str(self.repo)], env=env)

    def checkout_implement(self, key: str, base: str, env: dict | None = None) -> str:
        """Branch KEY: the existing origin/KEY on a re-run, else a new branch from origin/BASE."""
        if git(["rev-parse", "--verify", "--quiet", "refs/remotes/origin/" + key], cwd=self.repo, env=env, check=False).returncode == 0:
            git(["checkout", "--quiet", "-B", key, "--track", "origin/" + key], cwd=self.repo, env=env)
            return "continued origin/" + key
        git(["checkout", "--quiet", "-B", key, "origin/" + base], cwd=self.repo, env=env)
        git(["branch", "--quiet", "--unset-upstream"], cwd=self.repo, env=env, check=False)
        return "new branch " + key + " from " + base

    def checkout_pull_request(self, number: int, env: dict | None = None) -> str:
        """The pull request's head: refs/pull/N/head (what `gh pr checkout N` fetches), else `gh pr checkout`."""
        branch = f"pr-{int(number)}"
        done = git(["fetch", "--quiet", "origin", f"refs/pull/{int(number)}/head:{branch}"], cwd=self.repo, env=env, check=False)
        if done.returncode == 0:
            git(["checkout", "--quiet", branch], cwd=self.repo, env=env)
            return f"pull request #{number} at refs/pull/{number}/head"
        from . import gh

        result = gh.run(["pr", "checkout", str(int(number))], env=env, cwd=str(self.repo))
        if result.returncode != 0:
            raise GitError(f"Could not check out pull request #{number}: " + (result.stderr or result.stdout).strip()[-800:])
        return f"pull request #{number} (gh pr checkout)"

    def checkout_base(self, base: str, env: dict | None = None) -> str:
        git(["checkout", "--quiet", "--detach", "origin/" + base], cwd=self.repo, env=env)
        return base

    def remove(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def safe_filename(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/")).strip() or "file"
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:120]
