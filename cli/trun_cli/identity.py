"""Who the commits of a job are by.

`[git_identity]` in config.toml (`trun git-identity --name … --email …`) wins. Without it, trun asks git what it
would use in a job's folder: a throwaway repository beside the workspaces, with the project's remote, so
`includeIf` rules for that folder or remote apply. git's guess from the host name does not count.

The identity reaches the agent and trun's own git commands as GIT_AUTHOR_* and GIT_COMMITTER_*. trun never
changes the person's git settings.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import config, gh
from .workspace import GitError, clone_url, git, safe

FIX = 'trun git-identity --name "Your Name" --email "you@example.com"'
PUBLIC_NOTE = ("This email becomes public in the commits of a public repository. GitHub's noreply address "
               "(github.com/settings/emails) keeps your own address private.")
EMAIL_VARS = ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL")
MAX_NAMED = 20  # commits named in the other-author warning
_IDENT = re.compile(r"^(.*) <([^<>]*)> \d+ [+-]\d+$")
_EMAIL = re.compile(r"^[^\s<>@]+@[^\s<>@]+$")


class IdentityError(RuntimeError):
    """There is no usable identity. The message says how to set one."""


@dataclass(frozen=True)
class Identity:
    name: str
    email: str
    source: str = ""

    def env(self) -> dict[str, str]:
        return {"GIT_AUTHOR_NAME": self.name, "GIT_AUTHOR_EMAIL": self.email,
                "GIT_COMMITTER_NAME": self.name, "GIT_COMMITTER_EMAIL": self.email}

    def exports(self) -> list[str]:
        """The shell lines a `trun next` session needs: trun does not start that agent itself."""
        return [f"export {name}={shlex.quote(value)}" for name, value in self.env().items()]

    def entry(self) -> dict[str, str]:
        return asdict(self)


def from_entry(entry: dict[str, Any]) -> Identity | None:
    """The identity a `trun next` job started with, from runs.json or trun.json."""
    data = entry.get("git_identity")
    if not isinstance(data, dict) or not data.get("name") or not data.get("email"):
        return None
    return Identity(str(data["name"]), str(data["email"]), str(data.get("source") or ""))


def _ask_git(cwd: Path | None, env: dict[str, str]) -> tuple[str, str]:
    """(name, email) git would put on a commit made in cwd, without guessing."""
    out = git(["-c", "user.useConfigOnly=true", "var", "GIT_AUTHOR_IDENT"], cwd=cwd, env=env, timeout=30).stdout
    match = _IDENT.match(out.strip())
    if match is None or not match.group(1).strip() or not match.group(2).strip():
        raise GitError("git gave no name and email")
    return match.group(1), match.group(2)


def checked(name: str, email: str, source: str) -> Identity:
    """An identity as git writes it (git drops some characters around a name), or IdentityError."""
    name, email = name.strip(), email.strip()
    if not name or re.search(r"[<>\x00-\x1f]", name):
        raise IdentityError("The name for commits must be one line of text without < or >.")
    if not _EMAIL.match(email):
        raise IdentityError("The email for commits must look like you@example.com.")
    try:
        name, email = _ask_git(None, {**gh.job_env(), **Identity(name, email).env()})
    except (GitError, OSError, subprocess.SubprocessError) as e:
        raise IdentityError(f"git does not accept this name and email: {e}") from None
    return Identity(name, email, source)


def find(cfg: dict[str, Any] | None = None, repo: str = "") -> Identity:
    """The identity for jobs of this repository ("owner/name"). Raises IdentityError when there is none."""
    cfg = config.load() if cfg is None else cfg
    saved = cfg.get("git_identity")
    if saved:
        if not isinstance(saved, dict) or not saved.get("name") or not saved.get("email"):
            raise IdentityError(f"[git_identity] in {config.config_path()} needs a name and an email. Run:\n  {FIX}")
        try:
            return checked(str(saved["name"]), str(saved["email"]), str(config.config_path()))
        except IdentityError as e:
            raise IdentityError(f"[git_identity] in {config.config_path()}: {e} Run:\n  {FIX}") from None
    return _from_git(repo)


def _from_git(repo: str) -> Identity:
    work = config.work_dir()
    env = gh.job_env()
    root: Path | None = None
    try:
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix=safe(repo.replace("/", "__")) + "-identity-", dir=str(work)))
        folder = root / "repo"
        git(["init", "--quiet", str(folder)], env=env, timeout=30)
        if repo:
            git(["remote", "add", "origin", clone_url(repo)], cwd=folder, env=env, timeout=30)
        name, email = _ask_git(folder, env)
        return Identity(name, email, _git_source(folder, env))
    except (GitError, OSError, subprocess.SubprocessError):
        raise IdentityError(f"There is no name and email for commits: git has none for trun's work folder ({work}). "
                            f"Set them with:\n  {FIX}") from None
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def _git_source(folder: Path, env: dict[str, str]) -> str:
    """Where git found the email, for `trun git-identity`."""
    if env.get("GIT_AUTHOR_EMAIL"):
        return "GIT_AUTHOR_EMAIL, kept by env_keep"
    for key in ("author.email", "user.email"):
        done = git(["config", "--show-origin", "--get", key], cwd=folder, env=env, timeout=30, check=False)
        if done.returncode == 0 and "\t" in done.stdout:
            return "git settings, " + done.stdout.split("\t", 1)[0].removeprefix("file:")
    return "git settings"


def current(cfg: dict[str, Any] | None = None) -> Identity:
    """The identity to show. Inside a job config.toml is closed: show what trun set for the job."""
    name, email = os.environ.get("GIT_AUTHOR_NAME", ""), os.environ.get("GIT_AUTHOR_EMAIL", "")
    if os.environ.get("TRUN_RUN_ID") and name and email:
        return Identity(name, email, "set by trun for this job")
    return find(cfg)


def head_commit(repo: Path, env: dict[str, str] | None = None) -> str:
    done = git(["rev-parse", "--verify", "--quiet", "HEAD"], cwd=repo, env=env, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def other_authors_warning(repo: Path, branch: str, start: str, who: Identity | None) -> str:
    """A warning naming the commits a job made on its branch under another author, or "". Never raises.

    The job's commits are those after `start` that no other remote branch has, so merging the base branch
    does not count. rev-list, not log: the clone's settings can make `git log` start a program."""
    if who is None or not start:
        return ""
    env = gh.job_env()
    try:
        ref = "refs/heads/" + branch
        if git(["rev-parse", "--verify", "--quiet", ref], cwd=repo, env=env, check=False).returncode != 0:
            ref = "HEAD"
        out = git(["rev-list", "--format=%h%x09%an%x09%ae", ref, "--not", start, "--exclude=origin/" + branch,
                   "--remotes"], cwd=repo, env=env, timeout=60).stdout
    except (GitError, OSError, subprocess.SubprocessError, ValueError):
        return ""
    named = []
    for line in out.splitlines():
        sha, tab, author = line.partition("\t")
        if not tab:
            continue  # rev-list's own "commit <sha>" line
        name, _, email = author.rpartition("\t")
        if (name, email) != (who.name, who.email):
            named.append(f"  {sha} by {name} <{email}>")
    if not named:
        return ""
    more = [f"  and {len(named) - MAX_NAMED} more"] if len(named) > MAX_NAMED else []
    return "\n".join([f"Warning: commits of this job are not by {who.name} <{who.email}>, the author trun set. "
                      "trun did not change them:", *named[:MAX_NAMED], *more])
