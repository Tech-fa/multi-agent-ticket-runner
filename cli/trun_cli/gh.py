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


# What a job may inherit from the person's environment. Prefixes end with _.
_KEEP_EXACT = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TZ", "TMPDIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "DOCKER_HOST",
})
_KEEP_PREFIXES = ("LC_", "XDG_")
_NEVER = frozenset({"TRUN_TOKEN"})


def env_keep_list(raw: object = None) -> list[str]:
    """`env_keep` from config.toml: names and PREFIX_* patterns. Anything else is ignored."""
    if raw is None:
        from . import config
        raw = config.load().get("env_keep")
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _kept_by_pattern(name: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("*") and len(pattern) > 1:
            if name.startswith(pattern[:-1]):
                return True
        elif name == pattern:
            return True
    return False


def allowed_in_job(name: str, extra: list[str] | None = None) -> bool:
    """True when this name may be copied from the person's environment into a job."""
    if name in _NEVER:
        return False
    if name in _KEEP_EXACT or name.startswith(_KEEP_PREFIXES):
        return True
    return _kept_by_pattern(name, extra if extra is not None else env_keep_list())


def held_back_count(base: dict | None = None, env_keep: list[str] | None = None) -> int:
    """How many of the person's variables a job will not inherit."""
    source = os.environ if base is None else base
    extra = env_keep_list() if env_keep is None else env_keep
    return sum(1 for name in source if not allowed_in_job(str(name), extra))


def held_back_line(count: int | None = None) -> str:
    n = held_back_count() if count is None else count
    noun = "variable" if n == 1 else "variables"
    return (f"Held back {n} environment {noun} from jobs. "
            'To keep one, set env_keep = ["NAME"] in config.toml.')


def job_env(base: dict | None = None, gh_token: str = "", gh_config_dir: str = "",
            env_keep: list[str] | None = None) -> dict[str, str]:
    source = os.environ if base is None else base
    extra = env_keep_list() if env_keep is None else env_keep
    env = {str(k): str(v) for k, v in source.items() if allowed_in_job(str(k), extra)}
    env.pop("TRUN_TOKEN", None)
    env.pop("GH_TOKEN", None)  # trun sets this from `gh auth token`, never copies a leftover
    env.pop("GH_CONFIG_DIR", None)  # trun sets this for an App token, never copies a leftover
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
