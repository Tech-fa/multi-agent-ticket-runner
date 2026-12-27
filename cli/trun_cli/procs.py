"""Stopping what a job left running (the idea of the server's old services/resources.py, on this machine).

A process belongs to a job when it is in the agent's process group, or when its working folder or its
command line is under the job's workspace (the agent runs with TMPDIR there, so browsers and dev servers it
started name it). Nothing is matched by name alone, and trun itself and every process above it (the shell,
the terminal, the person's own agent session in `trun next`) are never touched.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def ancestors(pid: int | None = None) -> set[int]:
    """This process and every parent up to init."""
    table = process_table()
    out: set[int] = set()
    current = os.getpid() if pid is None else pid
    while current > 1 and current not in out:
        out.add(current)
        current = table.get(current, {}).get("ppid", 0)
    out.add(os.getppid())
    return out


def process_table() -> dict[int, dict]:
    """pid -> {ppid, pgid, command}."""
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,command="], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return {}
    table: dict[int, dict] = {}
    for line in done.stdout.splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(\d+)\s+(.*)$", line)
        if m:
            table[int(m.group(1))] = {"ppid": int(m.group(2)), "pgid": int(m.group(3)), "command": m.group(4)}
    return table


def _cwds(pids: list[int]) -> dict[int, str]:
    """pid -> working folder, from /proc (Linux) or lsof (macOS). Unknown pids are left out."""
    out: dict[int, str] = {}
    if sys.platform.startswith("linux"):
        for pid in pids:
            try:
                out[pid] = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                pass
        return out
    try:
        done = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(str(p) for p in pids)],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return out
    pid = 0
    for line in done.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:] or 0)
        elif line.startswith("n") and pid:
            out[pid] = line[1:]
    return out


def _all_cwds() -> dict[int, str]:
    """pid -> working folder for every process we can see, when `ps` is not available."""
    if sys.platform.startswith("linux"):
        out: dict[int, str] = {}
        try:
            names = os.listdir("/proc")
        except OSError:
            return out
        for name in names:
            if name.isdigit():
                try:
                    out[int(name)] = os.readlink(f"/proc/{name}/cwd")
                except OSError:
                    pass
        return out
    try:
        done = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    pid = 0
    for line in done.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:] or 0)
        elif line.startswith("n") and pid:
            out[pid] = line[1:]
    return out


def spellings(folder: Path) -> list[str]:
    """The folder as a command line may spell it (macOS: /var is /private/var, /tmp is /private/tmp)."""
    text = str(folder).rstrip("/")
    found = {text, os.path.realpath(text)}
    for a, b in (("/private/var/", "/var/"), ("/private/tmp/", "/tmp/")):
        for value in list(found):
            if value.startswith(a):
                found.add(b + value[len(a):])
            elif value.startswith(b):
                found.add(a + value[len(b):])
    return sorted(found, key=len, reverse=True)


def _names(command: str, folders: list[str]) -> bool:
    return any(re.search(re.escape(f) + r"(/|\s|$|['\"])", command) for f in folders)


def leftovers(workspace: Path, pgids: list[int] | None = None, by_cwd: bool = True) -> list[int]:
    """The processes to stop for this workspace (never trun or its ancestors). by_cwd=False matches only command
    lines (interactive runs: the person's own editor may have the clone open)."""
    table = process_table()
    keep = ancestors()
    folders = spellings(workspace)
    found = []
    candidates = [pid for pid in table if pid not in keep and pid > 1]
    for pid in candidates:
        info = table[pid]
        if pgids and info["pgid"] in pgids:
            found.append(pid)
        elif _names(info["command"], folders):
            found.append(pid)
    rest = [p for p in candidates if p not in found]
    cwds = _cwds(rest) if rest and by_cwd else {}
    if not table and by_cwd:
        # `ps` can be unavailable; cwd from lsof or /proc still finds leftover jobs.
        cwds = _all_cwds()
        rest = [pid for pid in cwds if pid not in keep and pid > 1]
    if by_cwd:
        for pid, cwd in cwds.items():
            if pid in rest and any(cwd == f or cwd.startswith(f + "/") for f in folders):
                found.append(pid)
    return sorted(set(found) - keep)


def kill_group(pgid: int, grace: float = 5.0) -> None:
    """SIGTERM the process group, then SIGKILL what is left after grace seconds."""
    if pgid <= 1 or pgid in ancestors():
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.time() + grace
    while time.time() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def stop_leftovers(workspace: Path, pgids: list[int] | None = None, grace: float = 3.0, by_cwd: bool = True) -> list[int]:
    """Stop every leftover process of the workspace. Returns the pids that were signalled."""
    for pgid in pgids or []:
        kill_group(pgid, grace)
    pids = leftovers(workspace, pgids, by_cwd)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.time() + grace
    alive = list(pids)
    while alive and time.time() < deadline:
        time.sleep(0.1)
        alive = [p for p in alive if _alive(p)]
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    return pids


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    try:  # a zombie child of ours counts as gone
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True


def pid_alive(pid: int) -> bool:
    """True when a process with this id exists. PermissionError means it exists and is not ours."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_started(pid: int) -> str:
    """A token that changes when this pid is reused. Empty when it cannot be read."""
    if pid <= 1:
        return ""
    stat = Path(f"/proc/{pid}/stat")
    if stat.is_file():
        try:
            text = stat.read_text(encoding="utf-8")
            rparen = text.rfind(")")
            fields = text[rparen + 2:].split()
            return fields[19] if len(fields) > 19 else ""
        except (OSError, IndexError):
            return ""
    try:
        done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (done.stdout or "").strip()


def same_process(pid: int, started: str) -> bool | None:
    """True when pid is still that process, False when it is gone or reused, None when unsure."""
    if pid <= 1:
        return False
    if not pid_alive(pid):
        return False
    current = process_started(pid)
    if not started or not current:
        return None
    return current == started


CONTAINER_LABEL = "trun.workspace"  # a container started for a job carries this label with the workspace's path


def remove_containers(workspace: Path) -> int:
    """Remove the Docker containers labelled with this workspace. They are not children of the agent, so stopping
    its processes leaves them running. Nothing is matched by name or image."""
    docker = shutil.which("docker")
    if docker is None:
        return 0
    try:
        done = subprocess.run([docker, "ps", "-aq", "--filter", f"label={CONTAINER_LABEL}={workspace}"],
                              capture_output=True, text=True, timeout=30)
        ids = done.stdout.split() if done.returncode == 0 else []
        if ids:
            subprocess.run([docker, "rm", "-f", "-v", *ids], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return 0  # Docker is off or stuck: never hold up the job for it
    return len(ids)
