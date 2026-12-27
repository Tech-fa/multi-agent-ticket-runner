"""Custom coding agents: settings from the person's own config.toml only.

A custom agent is any terminal program that takes a prompt, works without asking
questions, and can run commands. trun never takes a command, check, state folder,
variable name or preset from the server, a ticket or a repository. Presets ship
inside this package.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from . import config

# Fields a custom [agents.NAME] table may hold. The documentation test reads this list.
CUSTOM_FIELDS = ("command", "model", "review_model", "check", "state", "pass_env", "output")
OUTPUTS = ("text", "claude", "grok", "cursor", "codex")
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RESERVED_NAMES = frozenset({*config.AGENTS, "add", "list", "remove", "test", "use", "help"})
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
WEEKLY_LIMIT_NOTE = (
    "Weekly token limits cannot count this agent: token usage is unavailable, never 0."
)


class CustomError(ValueError):
    """A custom-agent setting is wrong. The message names the field."""


def presets() -> dict[str, dict[str, Any]]:
    """Ready-made settings shipped inside the CLI. Never loaded from a server or a repository."""
    path = Path(__file__).with_name("presets.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_builtin(name: str) -> bool:
    return name in config.AGENTS


def is_custom_name(name: str) -> bool:
    return bool(NAME_RE.match(name)) and name not in RESERVED_NAMES


def name_problem(name: str) -> str:
    if not name:
        return "The agent name is empty. Use lowercase letters, digits and dashes."
    if name in config.AGENTS:
        return f"{name!r} is a built-in agent. Choose it with `trun agent {name}`."
    if name in RESERVED_NAMES:
        return f"{name!r} is reserved. Pick another name."
    if not NAME_RE.match(name):
        return (f"The agent name {name!r} is not allowed. Use lowercase letters, digits and dashes, "
                "and do not use a built-in name.")
    return ""


def custom_names(cfg: dict[str, Any] | None = None) -> list[str]:
    cfg = config.load() if cfg is None else cfg
    agents = cfg.get("agents") if isinstance(cfg.get("agents"), dict) else {}
    found = []
    for name, entry in agents.items():
        if is_custom_name(str(name)) and isinstance(entry, dict) and entry.get("command"):
            found.append(str(name))
    return found


def is_custom(name: str, cfg: dict[str, Any] | None = None) -> bool:
    if is_builtin(name) or not is_custom_name(name):
        return False
    cfg = config.load() if cfg is None else cfg
    entry = config.agent_settings(cfg, name)
    return bool(entry.get("command"))


def known_agent(name: str, cfg: dict[str, Any] | None = None) -> bool:
    return is_builtin(name) or is_custom(name, cfg)


def settings_of(name: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validated custom settings, or CustomError naming the field."""
    cfg = config.load() if cfg is None else cfg
    problem = name_problem(name)
    if problem:
        raise CustomError(problem)
    raw = config.agent_settings(cfg, name)
    if not raw:
        raise CustomError(f"config.toml has no [agents.{name}] table. Run `trun agent add {name}`.")
    return validate(name, raw)


def validate(name: str, raw: dict[str, Any], *, program: str = "") -> dict[str, Any]:
    """Return a clean settings dict, or raise CustomError naming the field."""
    problem = name_problem(name)
    if problem:
        raise CustomError(problem)
    if not isinstance(raw, dict):
        raise CustomError(f"[agents.{name}] must be a table.")
    unknown = sorted(str(k) for k in raw if str(k) not in CUSTOM_FIELDS)
    if unknown:
        raise CustomError(f"[agents.{name}] has an unknown field {unknown[0]!r}. "
                          "Allowed: " + ", ".join(CUSTOM_FIELDS) + ".")
    command = _string_list(raw.get("command"), "command", required=True)
    if not any("{prompt}" in part for part in command):
        raise CustomError("command must include {prompt}, as its own argument or inside one.")
    if any(part.strip() == "" for part in command):
        raise CustomError("command cannot contain an empty argument.")
    check = _string_list(raw.get("check"), "check", required=False)
    state = _string_list(raw.get("state"), "state", required=False)
    pass_env = _string_list(raw.get("pass_env"), "pass_env", required=False)
    for item in pass_env:
        if "=" in item or not ENV_NAME_RE.match(item):
            raise CustomError("pass_env holds variable names only, never values. "
                              f"{item!r} is not a variable name.")
    output = str(raw.get("output") or "text").strip() or "text"
    if output not in OUTPUTS:
        raise CustomError("output must be \"text\" or one of: " + ", ".join(OUTPUTS[1:]) + ".")
    model = _optional_str(raw.get("model"), "model")
    review_model = _optional_str(raw.get("review_model"), "review_model")
    program_path = program or _which(command[0])
    for folder in state:
        why = state_problem(folder, program_path)
        if why:
            raise CustomError("state: " + why)
    return {
        "command": command,
        "check": check,
        "state": state,
        "pass_env": pass_env,
        "output": output,
        "model": model,
        "review_model": review_model,
    }


def _optional_str(value: Any, field: str) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise CustomError(f"{field} must be text.")
    return value


def _string_list(value: Any, field: str, *, required: bool) -> list[str]:
    if value is None:
        if required:
            raise CustomError(f"{field} is required and must be a list of strings.")
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise CustomError(f"{field} must be a list of strings.")
    return [str(x) for x in value]


def _which(program: str) -> str:
    path = Path(program).expanduser()
    if path.is_file():
        return str(path)
    return shutil.which(program) or program


def build_argv(command: list[str], prompt: str, model: str = "") -> list[str]:
    """Replace {prompt} and {model}. Never uses a shell. Drops a lone {model} and the option before it."""
    out: list[str] = []
    for part in command:
        if part == "{model}":
            if model:
                out.append(model)
            elif out and str(out[-1]).startswith("-"):
                out.pop()
            continue
        text = part.replace("{prompt}", prompt)
        if "{model}" in text:
            if model:
                text = text.replace("{model}", model)
            else:
                text = text.replace("{model}", "")
        out.append(text)
    return out


def command_fingerprint(settings: dict[str, Any]) -> str:
    return json.dumps(settings.get("command") or [], ensure_ascii=False)


def state_problem(folder: str, program: str = "") -> str:
    """Why this state folder is refused, or '' when it is allowed. Follows links."""
    from . import sandbox

    raw = str(folder or "").strip()
    if not raw:
        return "a state folder is empty."
    try:
        resolved = Path(sandbox.real(raw))
    except OSError:
        return f"{raw} cannot be resolved."
    home = Path(sandbox.real(Path.home()))
    trun_homes = {Path(sandbox.real(config.home())), Path(sandbox.real(home / ".trun"))}
    if resolved == Path("/") or str(resolved) == "/":
        return f"{raw} is /. Pick a folder the agent writes, such as ~/.my-agent."
    if resolved == home:
        return f"{raw} is the home folder. Pick a folder the agent writes, such as ~/.my-agent."
    if _is_parent(resolved, home):
        return f"{raw} is a parent of the home folder."
    for trun_home in trun_homes:
        if resolved == trun_home or _is_parent(resolved, trun_home):
            return f"{raw} is trun's own folder ({trun_home})."
        if _under(trun_home, resolved) and resolved != trun_home:
            # A folder inside TRUN_HOME that is not the job workspace is still trun's.
            work = Path(sandbox.real(trun_home / "work"))
            if not (_under(resolved, work) or resolved == work):
                return f"{raw} is inside trun's own folder ({trun_home})."
    for denied in sandbox.deny_paths():
        target = Path(sandbox.real(denied))
        if resolved == target or _under(resolved, target):
            return f"{raw} is on the sandbox deny list ({denied})."
        if _under(target, resolved):
            return f"{raw} contains a path on the sandbox deny list ({denied})."
    if program:
        prog = Path(sandbox.real(program))
        holder = prog.parent if prog.suffix or prog.is_file() or prog.exists() else prog
        if prog.exists():
            holder = prog.parent
        if resolved == holder or resolved == prog:
            return f"{raw} is the folder holding the agent's program ({holder})."
        if _under(prog, resolved):
            return f"{raw} contains the agent's program ({prog})."
    return ""


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_parent(path: Path, child: Path) -> bool:
    return path != child and _under(child, path)


def expand_state(folders: list[str]) -> list[Path]:
    return [Path(os.path.expanduser(item)) for item in folders]


def pass_env_values(names: list[str], source: dict[str, str] | None = None) -> dict[str, str]:
    """Copy named variables. Values are never returned to a log or the config file."""
    env = os.environ if source is None else source
    out: dict[str, str] = {}
    for name in names:
        if name in env and name != "TRUN_TOKEN":
            out[name] = str(env[name])
    return out


def format_toml(name: str, settings: dict[str, Any]) -> str:
    """The [agents.NAME] table as a person would write it. Names only, never values."""
    lines = [f"[agents.{name}]", "command = " + json.dumps(settings.get("command") or [])]
    if settings.get("model"):
        lines.append("model = " + json.dumps(settings["model"]))
    if settings.get("review_model"):
        lines.append("review_model = " + json.dumps(settings["review_model"]))
    if settings.get("check"):
        lines.append("check = " + json.dumps(settings["check"]))
    if settings.get("state"):
        lines.append("state = " + json.dumps(settings["state"]))
    if settings.get("pass_env"):
        lines.append("pass_env = " + json.dumps(settings["pass_env"]))
    lines.append("output = " + json.dumps(settings.get("output") or "text"))
    return "\n".join(lines) + "\n"


def usage_unavailable(name: str, cfg: dict[str, Any] | None = None) -> bool:
    if not is_custom(name, cfg):
        return False
    try:
        return settings_of(name, cfg).get("output") == "text"
    except CustomError:
        return True
