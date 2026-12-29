"""~/.trun (or $TRUN_HOME): config.toml, the API token, the open runs, workspaces and mirrors.

config.toml:

    server = "https://tickets.example.com"
    agent = "claude"            # claude | grok | codex, or a custom name added with `trun agent add`
                                # (cursor still accepted for machines already set to it)
    at_a_time = 1               # jobs `trun work` runs in parallel
    quiet_seconds = 300         # no agent output for this long: stop it and give the job back
    max_minutes = 60            # a job running longer: stop it and report need-help
    token_id = 12               # the server's id of this machine's API token (for logout)
    accepted_unattended = true  # you confirmed the warning: agents run with permission prompts off (`--yes` sets it too)
    can = ["browser"]           # set by `trun can`: hands-on review tests this agent can do. Missing: trun finds
                                # a browser by itself at start. Empty (`trun can --none`): none of them.
    env_keep = ["NAME", "PREFIX_*"]  # extra environment variables jobs may inherit (names or PREFIX_*)
    sandbox = "auto"            # auto | required | off. auto: use bwrap (Linux) or sandbox-exec (macOS) when present.
                                # trun work refuses to start without a working sandbox unless this is "off"
    sandbox_deny = []           # extra paths the sandbox may not read
    sandbox_write = []          # extra paths the sandbox may write
    auto_update = "ask"         # ask | on | off. Whether this server may replace trun on this machine
    trusted_builds = "Tech-fa/multi-agent-ticket-runner"  # GitHub owner/repo whose signed CLI releases this machine installs
    when_limited = "wait"       # wait, or the name of another agent set up on this machine

    [git_identity]              # who the commits of jobs are by, set by `trun git-identity`. Missing: git's settings
    name = "Your Name"
    email = "you@example.com"

    [agents.claude]
    bin = "/usr/local/bin/claude"   # default: found on PATH
    model = "opus"                  # `trun agent claude --model …`; passed as --model on each job
    review_model = "sonnet"         # optional; reviews only (`trun agent --review-model …`), else model
    args = []                       # extra arguments, added after trun's own (do not also set --model here)
    flags = []                      # replaces trun's default headless/permission flags (see `trun agent --show`)

    [agents.my-agent]               # a custom agent: see docs/custom-agents.md
    command = ["my-agent", "run", "--model", "{model}", "{prompt}"]
    check = ["my-agent", "status"]  # optional: exit 0 means signed in
    state = ["~/.my-agent"]         # folders the sandbox lets it write
    pass_env = ["MY_AGENT_API_KEY"] # variable names only, never values
    output = "text"                 # or claude, grok, cursor, codex

The token is not in this file: it is in the OS keychain (service "trun", user = the server URL), or, when no
keychain works, in ~/.trun/credentials with mode 0600.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

import tomli_w

AGENTS = ("claude", "grok", "codex", "cursor")
# Names offered in help and on the board. `cursor` stays accepted so existing machines keep working.
OFFERED_AGENTS = ("claude", "grok", "codex")
CURSOR_MOVE_NOTE = 'This machine is still set to agent = "cursor". To move to Grok Build, run `trun agent grok`.'
# What an agent can do for a ticket's hands-on review test, beyond a terminal (the server's TEST_NEEDS).
ABILITIES = {
    "browser": "drive a web browser: open pages, click, type, take screenshots",
    "desktop": "open and click through a desktop app (screen control)",
    "mobile": "run the app in an iOS or Android simulator or emulator",
}


def can_is_set(cfg: dict[str, Any]) -> bool:
    """True when a person set `can` (`trun can browser` or `trun can --none`). Missing means automatic."""
    return "can" in cfg


def abilities(cfg: dict[str, Any]) -> list[str]:
    """The `can` list of config.toml, known names only, in ABILITIES order. Missing or empty: none."""
    raw = cfg.get("can")
    chosen = {str(c).strip().lower() for c in raw} if isinstance(raw, list) else set()
    return [name for name in ABILITIES if name in chosen]
DEFAULTS: dict[str, Any] = {"server": "", "agent": "claude", "at_a_time": 1, "quiet_seconds": 300, "max_minutes": 60,
                            "env_keep": [], "sandbox": "auto", "auto_update": "ask",
                            "trusted_builds": "Tech-fa/multi-agent-ticket-runner", "when_limited": "wait"}
KEYRING_SERVICE = "trun"


def home() -> Path:
    value = os.environ.get("TRUN_HOME", "")
    return Path(value).expanduser() if value else Path.home() / ".trun"


def ensure_home() -> Path:
    root = home()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def config_path() -> Path:
    return home() / "config.toml"


def load() -> dict[str, Any]:
    path = config_path()
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            data = {}  # sandboxed job: config.toml is on the deny list
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise SystemExit(f"{path} is not valid TOML: {e}") from None
    out = {**DEFAULTS, **data}
    if not isinstance(out.get("agents"), dict):
        out["agents"] = {}
    return out


def save(config: dict[str, Any]) -> Path:
    ensure_home()
    path = config_path()
    clean = {k: v for k, v in config.items() if v is not None and not (k == "agents" and not v)}
    _atomic_write(path, tomli_w.dumps(clean), 0o600)
    return path


def update(**values: Any) -> dict[str, Any]:
    config = load()
    config.update(values)
    save(config)
    return config


def agent_settings(config: dict[str, Any], agent: str) -> dict[str, Any]:
    found = (config.get("agents") or {}).get(agent)
    return found if isinstance(found, dict) else {}


def args_has_model_flag(args: list[str]) -> bool:
    """True when args already pass a model (--model, --model=…, or -m)."""
    i = 0
    while i < len(args):
        arg = str(args[i])
        if arg in ("--model", "-m"):
            return True
        if arg.startswith("--model=") or arg.startswith("-m="):
            return True
        i += 1
    return False


def model_for_job(settings: dict[str, Any], kind: str) -> str:
    """The model trun passes for this job kind, or "" when the agent uses its default."""
    args = [str(a) for a in settings.get("args") or []]
    if args_has_model_flag(args):
        return ""
    if kind == "review":
        value = settings.get("review_model") or settings.get("model")
    else:
        value = settings.get("model")
    return str(value) if value else ""


def agent_extra_args(settings: dict[str, Any], kind: str) -> list[str]:
    """The agent's configured args plus --model when set in config (never duplicates args' model flag)."""
    args = [str(a) for a in settings.get("args") or []]
    if args_has_model_flag(args):
        return args
    model = model_for_job(settings, kind)
    return [*args, "--model", model] if model else args


def work_model_bit(settings: dict[str, Any]) -> str:
    """Suffix for `trun work`'s start line when a model is configured, else ""."""
    impl = model_for_job(settings, "implement")
    rev = model_for_job(settings, "review")
    if impl and rev and rev != impl:
        return f", model {impl} (reviews {rev})"
    if impl or rev:
        return f", model {impl or rev}"
    return ""


def set_agent_setting(agent: str, **values: Any) -> dict[str, Any]:
    config = load()
    agents = dict(config.get("agents") or {})
    entry = dict(agents.get(agent) or {})
    for k, v in values.items():
        if v is None:
            entry.pop(k, None)
        else:
            entry[k] = v
    agents[agent] = entry
    config["agents"] = agents
    save(config)
    return config


def _atomic_write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    os.chmod(path, mode)


# --- the API token ------------------------------------------------------------------------------------------

def _keyring() -> Any:
    """The keyring module, or None when it is missing, disabled (TRUN_NO_KEYRING=1), or has no usable backend."""
    if os.environ.get("TRUN_NO_KEYRING", "") not in ("", "0"):
        return None
    try:
        import keyring
        from keyring.backends import fail
    except Exception:  # noqa: BLE001 - any import problem means no keyring
        return None
    try:
        if isinstance(keyring.get_keyring(), fail.Keyring):
            return None
    except Exception:  # noqa: BLE001
        return None
    return keyring


def credentials_path() -> Path:
    return home() / "credentials"


def _read_file_tokens() -> dict[str, str]:
    path = credentials_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _write_file_tokens(tokens: dict[str, str]) -> None:
    path = credentials_path()
    if not tokens:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    _atomic_write(path, json.dumps(tokens, indent=2) + "\n", 0o600)


def store_token(server: str, token: str) -> str:
    """Keep the API token for this server. Returns where: "keychain" or the credentials file path."""
    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(KEYRING_SERVICE, server, token)
            tokens = _read_file_tokens()
            if tokens.pop(server, None) is not None:
                _write_file_tokens(tokens)
            return "keychain"
        except Exception:  # noqa: BLE001 - fall back to the file
            pass
    tokens = _read_file_tokens()
    tokens[server] = token
    _write_file_tokens(tokens)
    return str(credentials_path())


def read_token(server: str) -> str:
    env = os.environ.get("TRUN_TOKEN", "")
    if env:
        return env
    kr = _keyring()
    if kr is not None:
        try:
            found = kr.get_password(KEYRING_SERVICE, server)
            if found:
                return str(found)
        except Exception:  # noqa: BLE001
            pass
    return _read_file_tokens().get(server, "")


def delete_token(server: str) -> bool:
    removed = False
    kr = _keyring()
    if kr is not None:
        try:
            if kr.get_password(KEYRING_SERVICE, server):
                kr.delete_password(KEYRING_SERVICE, server)
                removed = True
        except Exception:  # noqa: BLE001
            pass
    tokens = _read_file_tokens()
    if tokens.pop(server, None) is not None:
        _write_file_tokens(tokens)
        removed = True
    return removed


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- open runs (runs.json) -----------------------------------------------------------------------------------

def runs_path() -> Path:
    return home() / "runs.json"


@contextlib.contextmanager
def _runs_lock() -> Iterator[None]:
    import fcntl

    ensure_home()
    with open(home() / ".runs.lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read_runs() -> dict[str, dict]:
    try:
        data = json.loads(runs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def runs() -> dict[str, dict]:
    with _runs_lock():
        return _read_runs()


def put_run(run_id: str, entry: dict) -> None:
    with _runs_lock():
        data = _read_runs()
        data[run_id] = {**data.get(run_id, {}), **entry}
        _atomic_write(runs_path(), json.dumps(data, indent=2) + "\n", 0o600)


def drop_run(run_id: str) -> None:
    with _runs_lock():
        data = _read_runs()
        if data.pop(run_id, None) is not None:
            _atomic_write(runs_path(), json.dumps(data, indent=2) + "\n", 0o600)


def work_dir() -> Path:
    return home() / "work"


def mirrors_dir() -> Path:
    return home() / "mirrors"


def skips_path() -> Path:
    return home() / "skips.json"
