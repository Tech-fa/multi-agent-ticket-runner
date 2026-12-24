"""Approval of a project's ticket-runner.yml commands before they run on this machine.

The answer is kept in ~/.trun/approved.json: a hash of requires, setup, services.up, services.down and
cleanup, per server and project. Whitespace-only and key-order changes of the file do not change the hash,
because it is taken from the parsed commands. A project with no commands needs no approval.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from typing import Any, Callable

from . import config

REASON = "the project's commands changed and are not approved on this machine"


def approved_path():
    return config.home() / "approved.json"


def payload(cfg: dict) -> dict:
    """The commands the hash covers, in a stable shape."""
    services = cfg.get("services") or {}
    up, down = services.get("up"), services.get("down")
    return {
        "requires": [{"name": r.get("name"), "op": r.get("op"), "version": r.get("version")}
                     for r in (cfg.get("requires") or [])],
        "setup": [str(c) for c in (cfg.get("setup") or [])],
        "services.up": None if up in (None, "") else str(up),
        "services.down": None if down in (None, "") else str(down),
        "cleanup": [str(c) for c in (cfg.get("cleanup") or [])],
    }


def digest(cfg: dict) -> str:
    blob = json.dumps(payload(cfg), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def needs_approval(cfg: dict) -> bool:
    """True when the project has setup, services or cleanup commands to run."""
    p = payload(cfg)
    return bool(p["setup"] or p["cleanup"] or p["services.up"] or p["services.down"])


def _read() -> dict:
    try:
        data = json.loads(approved_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    config.ensure_home()
    path = approved_path()
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex[:6])
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def entry(server: str, project_id: int) -> dict | None:
    found = (_read().get(str(server).rstrip("/")) or {}).get(str(int(project_id)))
    return found if isinstance(found, dict) else None


def is_approved(server: str, project_id: int, cfg: dict) -> bool:
    if not needs_approval(cfg):
        return True
    found = entry(server, project_id)
    return bool(found) and str(found.get("hash") or "") == digest(cfg)


def was_approved(server: str, project_id: int) -> bool:
    return entry(server, project_id) is not None


def record(server: str, project_id: int, cfg: dict, name: str = "") -> None:
    data = _read()
    key = str(server).rstrip("/")
    projects = dict(data.get(key) or {})
    projects[str(int(project_id))] = {"hash": digest(cfg), "name": name, "commands": payload(cfg)}
    data[key] = projects
    _write(data)


def listed() -> list[tuple[str, str, dict]]:
    """(server, project id, entry) for everything approved on this machine."""
    out = []
    for server, projects in sorted(_read().items()):
        if not isinstance(projects, dict):
            continue
        for pid, item in sorted(projects.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
            if isinstance(item, dict):
                out.append((str(server), str(pid), item))
    return out


def format_commands(cfg_or_payload: dict) -> str:
    p = cfg_or_payload if "services.up" in cfg_or_payload else payload(cfg_or_payload)
    lines = []
    requires = p.get("requires") or []
    lines.append("requires:")
    if requires:
        for r in requires:
            bit = str(r.get("name") or "")
            if r.get("op") and r.get("version"):
                bit += f" {r['op']} {r['version']}"
            lines.append("  " + bit)
    else:
        lines.append("  (none)")
    for label, key in (("setup", "setup"), ("cleanup", "cleanup")):
        lines.append(label + ":")
        cmds = p.get(key) or []
        if cmds:
            lines.extend("  " + c for c in cmds)
        else:
            lines.append("  (none)")
    for label in ("services.up", "services.down"):
        lines.append(label + ":")
        lines.append("  " + (p.get(label) or "(none)"))
    return "\n".join(lines)


def format_diff(old: dict, new: dict) -> str:
    """What changed between two payloads (or configs)."""
    a = old if "services.up" in old else payload(old)
    b = new if "services.up" in new else payload(new)
    lines = []
    for key in ("requires", "setup", "services.up", "services.down", "cleanup"):
        if a.get(key) != b.get(key):
            lines.append(key + ":")
            lines.append("  was:")
            lines.extend(_diff_value(a.get(key), indent="    "))
            lines.append("  now:")
            lines.extend(_diff_value(b.get(key), indent="    "))
    return "\n".join(lines)


def _diff_value(value: Any, indent: str) -> list[str]:
    if value in (None, "", []):
        return [indent + "(none)"]
    if isinstance(value, list):
        if value and isinstance(value[0], dict):
            out = []
            for r in value:
                bit = str(r.get("name") or "")
                if r.get("op") and r.get("version"):
                    bit += f" {r['op']} {r['version']}"
                out.append(indent + bit)
            return out or [indent + "(none)"]
        return [indent + str(v) for v in value]
    return [indent + str(value)]


def can_ask() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def confirm() -> bool:
    import click
    import typer

    try:
        return bool(typer.confirm("Run these commands on this machine?", default=False))
    except click.exceptions.Abort:
        return False


def project_label(project: dict) -> str:
    from .project_cmd import project_slug

    name = str(project.get("name") or "")
    slug = project_slug(name) if name else ""
    return slug or str(project.get("id") or "project")


def hint(project: dict) -> str:
    return "trun approve " + project_label(project)


class NotApproved(Exception):
    """The project's commands are not approved on this machine."""


def ensure(server: str, project: dict, cfg: dict, say: Callable[[str], None]) -> None:
    """Allow the commands to run, or raise NotApproved.

    First time on this machine, with a terminal: show the commands and ask. Otherwise refuse so `trun work`
    can give the job back without waiting.
    """
    pid = int(project.get("id") or 0)
    if is_approved(server, pid, cfg):
        return
    first = not was_approved(server, pid)
    if first and can_ask():
        say("This project's ticket-runner.yml runs these commands on this machine:")
        say(format_commands(cfg))
        if confirm():
            record(server, pid, cfg, str(project.get("name") or ""))
            from . import jobrun
            jobrun.unskip_project(pid)
            say("Approved. trun will ask again if these commands change.")
            return
        say("Not approved; the commands were not run. Run `" + hint(project) + "` when you want to approve them.")
    else:
        previous = entry(server, pid)
        if previous and previous.get("commands"):
            say("The project's commands changed:")
            say(format_diff(previous["commands"], cfg))
        else:
            say("This project's ticket-runner.yml runs these commands on this machine:")
            say(format_commands(cfg))
        say("They are not approved on this machine. Run `" + hint(project) + "`.")
    raise NotApproved(REASON)
