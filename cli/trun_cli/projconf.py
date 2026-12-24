"""ticket-runner.yml as trun reads it from the base branch, and the `requires` check.

The schema is the server's (backend services/project_config.py); this is a small local reader of the fields
trun uses around the agent: requires, setup, services, cleanup, test. Commands always come from
origin/<base>, never from the checked-out branch: a pull request must not choose what runs on the
reviewer's machine. The server already refuses work for a project whose file is invalid, so here a
problem only falls back to the job's own copy of the config.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

CONFIG_FILE = "ticket-runner.yml"
OPS = (">=", "<=", "==", "!=", ">", "<")
_REQUIRE_RE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._+-]*)\s*(?:([<>=!~^]+)\s*(\S+))?\s*")
_VERSION_IN_TEXT = re.compile(r"(\d+(?:\.\d+)+|\d+)")


def parse_requirement(text: Any) -> dict:
    """"git" or "node >= 20" -> {name, op, version}. Raises ValueError."""
    if isinstance(text, dict):
        name = str(text.get("name") or "")
        if not name:
            raise ValueError("a requires entry needs a name")
        return {"name": name, "op": text.get("op"), "version": None if text.get("version") is None else str(text["version"])}
    if not isinstance(text, str):
        raise ValueError("a requires entry must be text such as 'git' or 'node >= 20'")
    m = _REQUIRE_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"'{text}' must be a tool name, optionally with a version: 'git' or 'node >= 20'")
    name, op, version = m.group(1), m.group(2), m.group(3)
    if op is None:
        return {"name": name, "op": None, "version": None}
    if op not in OPS:
        raise ValueError(f"unknown operator '{op}' in '{text}'")
    if not version or not version[0].isdigit():
        raise ValueError(f"'{text}' needs a version after '{op}'")
    return {"name": name, "op": op, "version": version}


def _list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    raise ValueError("must be a list of commands")


def normalise(data: dict) -> dict:
    """The fields trun uses, in the server's normalised shape. Raises ValueError."""
    if not isinstance(data, dict):
        raise ValueError("the file must be a mapping of fields")
    services = data.get("services") or {}
    if not isinstance(services, dict):
        raise ValueError("services must be a mapping with up and down")
    review = data.get("review") or {}
    requires = data.get("requires") or []
    if not isinstance(requires, list):
        raise ValueError("requires must be a list")
    return {
        "requires": [parse_requirement(r) for r in requires],
        "setup": _list(data.get("setup")),
        "test": None if data.get("test") is None else str(data["test"]),
        "build": _list(data.get("build")),
        "services": {"up": services.get("up"), "down": services.get("down")},
        "cleanup": _list(data.get("cleanup")),
        "review": {"merge_method": str((review or {}).get("merge_method") or "merge")},
        "skills": data.get("skills") or {},
        "pull_request": data.get("pull_request") or {},
    }


def from_job(job_config: Any) -> dict:
    data = job_config if isinstance(job_config, dict) else {}
    try:
        return normalise(data)
    except ValueError:
        return normalise({})


def _git_show(repo: Path, spec: str) -> bytes | None:
    """The blob at `spec` (`origin/main:ticket-runner.yml`), or None when git cannot show it."""
    try:
        done = subprocess.run(["git", "show", spec], cwd=str(repo), capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def read(repo: Path, job_config: Any, base: str = "main") -> tuple[dict, str]:
    """(config, note): origin/<base>'s ticket-runner.yml when it is there and readable, else the job's copy."""
    raw = _git_show(Path(repo), f"origin/{base}:{CONFIG_FILE}")
    if raw is None:
        return from_job(job_config), ""
    try:
        data = yaml.safe_load(raw.decode("utf-8")) or {}
        return normalise(data), ""
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as e:
        return from_job(job_config), f"{CONFIG_FILE} in the clone could not be read ({e}); using the server's copy."


def changed_from_base(repo: Path, base: str) -> bool:
    """True when HEAD's ticket-runner.yml is not the same blob as origin/<base>'s."""
    try:
        done = subprocess.run(["git", "diff", "--quiet", f"origin/{base}", "HEAD", "--", CONFIG_FILE],
                              cwd=str(repo), capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 1


# --- requires --------------------------------------------------------------------------------------------------

def version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", text)[:4])


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    n = max(len(a), len(b))
    a2, b2 = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return (a2 > b2) - (a2 < b2)


def version_ok(found: str, op: str, wanted: str) -> bool:
    a, b = version_tuple(found), version_tuple(wanted)
    if op == "==":
        # "node == 20" accepts 20.x: compare only the parts given.
        return a[:len(b)] == b
    if op == "!=":
        return a[:len(b)] != b
    c = _cmp(a, b)
    return {">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0}[op]


def tool_version(binary: str) -> str:
    """The first version-looking number in `<binary> --version` (stdout, then stderr). '' when none."""
    try:
        done = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    for text in (done.stdout, done.stderr):
        m = _VERSION_IN_TEXT.search(text or "")
        if m:
            return m.group(1)
    return ""


def missing_requirements(requires: list[dict], which=shutil.which, version_of=tool_version) -> list[str]:
    """What this machine lacks, as the person reads it: ["docker", "node >= 20 (found 18.19.0)"]."""
    missing: list[str] = []
    for req in requires:
        name, op, wanted = req["name"], req.get("op"), req.get("version")
        path = which(name)
        if path is None:
            missing.append(name + (f" {op} {wanted}" if op else ""))
            continue
        if op and wanted:
            found = version_of(path)
            if not found:
                missing.append(f"{name} {op} {wanted} (its version could not be read)")
            elif not version_ok(found, op, wanted):
                missing.append(f"{name} {op} {wanted} (found {found})")
    return missing
