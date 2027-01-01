"""A job's workspace: ~/.trun/work/<name>-<random>/ with

    repo/       the clone (from a per-repository mirror, so it is fast). `trun work` keeps it between jobs
                (warm.py): the code is reset, what git ignores (installed packages) stays
    files/      the ticket's attachments, downloaded through the API
    tmp/        the agent's TMPDIR, and where its zsh writes here-documents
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


KEPT_FOLDERS = ("node_modules", ".venv", "venv")  # kept between jobs even when .gitignore forgets them
# Copies of the clone's git files, kept in the workspace root (outside repo/) so refresh can put them back.
CLONE_GIT_CONFIG = "git-config"
CLONE_GIT_EXCLUDE = "git-info-exclude"
CLONE_GIT_ATTRIBUTES = "git-info-attributes"
SNAPSHOT_FILES = (CLONE_GIT_CONFIG, CLONE_GIT_EXCLUDE, CLONE_GIT_ATTRIBUTES)
HOOKS_OFF = ["-c", "core.hooksPath=/dev/null"]


class GitError(RuntimeError):
    pass


def clone_url(repo: str) -> str:
    owner, _, name = repo.partition("/")
    template = os.environ.get("TRUN_GIT_URL_TEMPLATE", "") or "https://github.com/{repo}.git"
    return template.format(repo=repo, owner=owner, name=name)


def temp_env(tmp: Path) -> dict[str, str]:
    """The variables that keep temp files of any job in `tmp`."""
    # zsh writes here-documents to $TMPPREFIX (default /tmp/zsh) and ignores TMPDIR; the sandbox blocks /tmp.
    return {"TMPDIR": str(tmp), "TMPPREFIX": str(tmp / "zsh")}


def safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", text) or "job"


def git(args: list[str], cwd: Path | str | None = None, env: dict | None = None, timeout: float = 900,
        check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", *HOOKS_OFF, *args], cwd=str(cwd) if cwd else None, env=env, capture_output=True,
                          text=True, timeout=timeout)
    if check and done.returncode != 0:
        named = args
        while len(named) >= 2 and named[0] == "-c":
            named = named[2:]  # -c key=value is not the command: keep "git clone … failed"
        raise GitError("git " + " ".join(named[:3]) + " failed: " + (done.stderr or done.stdout).strip()[-1500:])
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
        self.gh = root / "gh"
        self.last: tuple[dict, dict] | None = None  # (config, environment) of the last job in a kept workspace
        # Clone-time git files, held in this process so a job cannot rewrite the copy refresh restores.
        self._clone_git: dict[str, bytes | None] | None = None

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

    def drop_gh(self) -> None:
        """Remove the job's gh config folder (the short-lived token), even when the workspace is kept."""
        shutil.rmtree(self.gh, ignore_errors=True)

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

    def clear_job(self) -> None:
        """Remove everything the last job left beside the clone (its report marker, brief, log, files)."""
        for path in self.root.iterdir():
            if path == self.repo or path.name in SNAPSHOT_FILES:
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        for d in (self.files, self.tmp, self.relay):
            d.mkdir(mode=0o700, exist_ok=True)

    def refresh(self, repo: str, env: dict | None = None) -> None:
        """Bring a kept clone to the state of a fresh one: no changes, no local branches, no stash, origin
        fetched. Git's own files (hooks, config, info, worktrees, modules) go back to what the clone had.
        Files git ignores and the usual package folders stay, so they are not installed again."""
        def run(*args: str) -> str:
            return git(list(args), cwd=self.repo, env=env).stdout

        dot = self.repo / ".git"
        if dot.is_symlink() or not dot.is_dir():
            raise GitError("kept clone's .git is not a directory")
        for name in ("index.lock", "HEAD.lock", "config.lock"):  # a git command that was stopped half way
            (dot / name).unlink(missing_ok=True)
        for name in ("rebase-merge", "rebase-apply"):
            shutil.rmtree(dot / name, ignore_errors=True)
        self._restore_clone_git()
        run("remote", "set-url", "origin", clone_url(repo))
        run("fetch", "--prune", "--quiet", "origin")
        run("reset", "--hard", "--quiet")
        run("checkout", "--quiet", "--force", "--detach")
        run("clean", "-ffdq", *(f"--exclude={name}" for name in KEPT_FOLDERS))
        branches = run("for-each-ref", "--format=%(refname:short)", "refs/heads").split()
        if branches:
            run("branch", "--quiet", "-D", *branches)
        run("stash", "clear")
        if env and env.get("GH_CONFIG_DIR"):
            git(["config", "--local", "credential.helper", ""], cwd=self.repo, env=env, check=False)
            git(["config", "--local", "--add", "credential.helper", "!gh auth git-credential"], cwd=self.repo, env=env)

    def clone(self, repo: str, env: dict | None = None) -> None:
        if self.repo.exists():
            try:
                self.refresh(repo, env)
                return
            except (GitError, OSError, subprocess.SubprocessError):
                shutil.rmtree(self.repo, ignore_errors=True)  # beyond repair: start from a fresh clone
        mirror = refresh_mirror(repo, env)
        # After a fetch git may write a commit-graph in the mirror; a --dissociate clone then
        # fails with "unable to parse commit". This -c applies to the clone only, not the new repo.
        git(["-c", "core.commitGraph=false", "clone", "--quiet", "--reference-if-able", str(mirror), "--dissociate", clone_url(repo), str(self.repo)], env=env)
        if env and env.get("GH_CONFIG_DIR"):
            git(["config", "--local", "credential.helper", ""], cwd=self.repo, env=env, check=False)
            git(["config", "--local", "--add", "credential.helper", "!gh auth git-credential"], cwd=self.repo, env=env)
        self._save_clone_git()

    def _save_clone_git(self) -> None:
        """Keep the git files a fresh clone wrote, outside the clone, so the next refresh can restore them."""
        dot = self.repo / ".git"
        _copy_file(dot / "config", self.root / CLONE_GIT_CONFIG)
        info = dot / "info"
        _copy_or_clear(info / "exclude", self.root / CLONE_GIT_EXCLUDE)
        _copy_or_clear(info / "attributes", self.root / CLONE_GIT_ATTRIBUTES)
        self._clone_git = {
            CLONE_GIT_CONFIG: (self.root / CLONE_GIT_CONFIG).read_bytes(),
            CLONE_GIT_EXCLUDE: (self.root / CLONE_GIT_EXCLUDE).read_bytes()
            if (self.root / CLONE_GIT_EXCLUDE).is_file() else None,
            CLONE_GIT_ATTRIBUTES: (self.root / CLONE_GIT_ATTRIBUTES).read_bytes()
            if (self.root / CLONE_GIT_ATTRIBUTES).is_file() else None,
        }

    def _trusted_clone_git(self) -> dict[str, bytes | None]:
        """The clone-time git files kept in this process. The workspace-root copy is rewritten from them."""
        saved = self._clone_git
        if not saved or not saved.get(CLONE_GIT_CONFIG):
            raise GitError("kept clone has no saved git config")
        self._write_snapshot(saved)
        return saved

    def _write_snapshot(self, saved: dict[str, bytes | None]) -> None:
        for name, data in saved.items():
            path = self.root / name
            _remove_path(path)
            if data is not None:
                path.write_bytes(data)

    def _restore_clone_git(self) -> None:
        """Put hooks, config, info, worktrees and modules back to the state of the fresh clone."""
        saved = self._trusted_clone_git()
        dot = self.repo / ".git"
        _write_bytes(dot / "config", saved[CLONE_GIT_CONFIG] or b"")
        self._reset_hooks()
        info = dot / "info"
        if info.is_symlink() or (info.exists() and not info.is_dir()):
            _remove_path(info)
        info.mkdir(exist_ok=True)
        exclude = saved.get(CLONE_GIT_EXCLUDE)
        attributes = saved.get(CLONE_GIT_ATTRIBUTES)
        if exclude is not None:
            _write_bytes(info / "exclude", exclude)
        else:
            _remove_path(info / "exclude")
        if attributes is not None:
            _write_bytes(info / "attributes", attributes)
        else:
            _remove_path(info / "attributes")
        self._remove_worktrees()
        _remove_path(dot / "modules")
        _remove_path(dot / "config.worktree")

    def _reset_hooks(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        _remove_path(hooks)
        hooks.mkdir(mode=0o755, exist_ok=True)

    def _remove_worktrees(self) -> None:
        folder = self.repo / ".git" / "worktrees"
        if folder.is_dir() and not folder.is_symlink():
            root = self.root.resolve()
            repo = self.repo.resolve()
            for child in list(folder.iterdir()):
                gitdir = child / "gitdir"
                if not gitdir.is_file():
                    continue
                try:
                    target = Path(gitdir.read_text(encoding="utf-8").strip())
                except OSError:
                    continue
                worktree = target.parent if target.name == ".git" else target
                try:
                    resolved = worktree.resolve()
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
                if resolved != repo and resolved.is_dir():
                    shutil.rmtree(resolved, ignore_errors=True)
        _remove_path(folder)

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


def _copy_file(src: Path, dest: Path) -> None:
    _write_bytes(dest, src.read_bytes())


def _write_bytes(dest: Path, data: bytes) -> None:
    _remove_path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def _copy_or_clear(src: Path, dest: Path) -> None:
    if src.is_file():
        _copy_file(src, dest)
    else:
        dest.unlink(missing_ok=True)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def safe_filename(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/")).strip() or "file"
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:120]
