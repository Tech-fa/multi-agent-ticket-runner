"""The GitHub CLI (`gh`) as trun uses it. trun never stores or uploads the GitHub token: it asks
`gh auth token` for it at job start, only to put GH_TOKEN into the environment of the agent, git and gh."""

from __future__ import annotations

import os
import shutil
import subprocess


class GhError(RuntimeError):
    pass


def gh_bin() -> str | None:
    return shutil.which("gh")


def run(args: list[str], env: dict | None = None, cwd: str | None = None, timeout: float = 300) -> subprocess.CompletedProcess:
    binary = gh_bin()
    if binary is None:
        raise GhError("The GitHub CLI `gh` is not installed. Install it (https://cli.github.com) and run `gh auth login`.")
    return subprocess.run([binary, *args], capture_output=True, text=True, env=env, cwd=cwd, timeout=timeout)


def auth_status() -> tuple[bool, str]:
    """(signed in, gh's own message)."""
    try:
        done = run(["auth", "status"], timeout=60)
    except (GhError, OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def login() -> str:
    """The signed-in GitHub login ('' when it cannot be read)."""
    try:
        done = run(["api", "user", "--jq", ".login"], timeout=60)
    except (GhError, OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def token() -> str:
    """`gh auth token`: only for the job's environment. Raises GhError when gh is not signed in."""
    try:
        done = run(["auth", "token"], timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise GhError(f"`gh auth token` failed: {e}") from None
    value = done.stdout.strip()
    if done.returncode != 0 or not value:
        raise GhError("`gh` is not signed in. Run `gh auth login`, then `trun github`.")
    return value


def setup_git() -> tuple[bool, str]:
    done = run(["auth", "setup-git"], timeout=60)
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def job_env(base: dict | None = None, gh_token: str = "") -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    if gh_token:
        env["GH_TOKEN"] = gh_token
    env.setdefault("GH_PROMPT_DISABLED", "1")
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env
