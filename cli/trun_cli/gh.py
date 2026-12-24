"""The GitHub CLI (`gh`) as trun uses it. When the server's GitHub App may write, a job's short-lived token
is written to a gh config folder in the workspace (`GH_CONFIG_DIR`); `GH_TOKEN` is not set, so a renewed file
is picked up. When the App may only read, trun falls back to `gh auth token` as GH_TOKEN."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path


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


def job_env(base: dict | None = None, gh_token: str = "", gh_config_dir: str = "") -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env.pop("GH_TOKEN", None)
    if gh_config_dir:
        env["GH_CONFIG_DIR"] = gh_config_dir
        env["GIT_CONFIG_COUNT"] = "2"
        env["GIT_CONFIG_KEY_0"] = "credential.helper"
        env["GIT_CONFIG_VALUE_0"] = ""
        env["GIT_CONFIG_KEY_1"] = "credential.helper"
        env["GIT_CONFIG_VALUE_1"] = "!gh auth git-credential"
    elif gh_token:
        env["GH_TOKEN"] = gh_token
    env.setdefault("GH_PROMPT_DISABLED", "1")
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def write_hosts(config_dir: Path, token: str) -> Path:
    """Write `<config_dir>/hosts.yml` (mode 0600) so `gh` and `gh auth git-credential` use this token."""
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    hosts = config_dir / "hosts.yml"
    text = "github.com:\n    oauth_token: " + token + "\n    git_protocol: https\n    user: x-access-token\n"
    tmp = config_dir / ".hosts.yml.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, hosts)
    os.chmod(hosts, stat.S_IRUSR | stat.S_IWUSR)
    return hosts


def read_hosts_token(config_dir: Path) -> str:
    try:
        for line in (config_dir / "hosts.yml").read_text(encoding="utf-8").splitlines():
            if "oauth_token:" in line:
                return line.split(":", 1)[1].strip()
    except OSError:
        return ""
    return ""
