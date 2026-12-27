"""The workspaces a running `trun work` keeps between jobs.

A fresh clone per job meant installing every package again for each ticket and each review. While `trun work`
runs, a finished job's workspace goes back to this pool and the next job of the same repository takes it: the
code is reset (Workspace.refresh), the installed packages and the project's services stay. One workspace is only
ever used by one job at a time, so `--at-a-time 2` keeps two. Everything is removed when trun stops.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable

from . import config, procs
from .workspace import Workspace

MARKER = "warm.pid"  # the trun process that owns a kept workspace


class Pool:
    """close_one(workspace) stops the workspace's services and processes and removes it."""

    def __init__(self, close_one: Callable[[Workspace], object]) -> None:
        self._close_one = close_one
        self._idle: dict[str, list[Workspace]] = {}
        self._lock = threading.Lock()

    def take(self, repo: str) -> tuple[Workspace, bool]:
        """A workspace for this repository, and whether an earlier job used it."""
        with self._lock:
            idle = self._idle.get(repo) or []
            ws = idle.pop() if idle else None
        reused = ws is not None
        if ws is None:
            ws = Workspace.create(repo.replace("/", "__"))
        else:
            ws.clear_job()
        (ws.root / MARKER).write_text(str(os.getpid()), encoding="utf-8")
        return ws, reused

    def give_back(self, repo: str, ws: Workspace) -> None:
        with self._lock:
            self._idle.setdefault(repo, []).append(ws)

    def close(self) -> None:
        with self._lock:
            idle = [ws for found in self._idle.values() for ws in found]
            self._idle.clear()
        for ws in idle:
            self._close_one(ws)


def _listed_workspaces() -> set[str]:
    try:
        runs = config.runs()
    except OSError:
        return set()
    found: set[str] = set()
    for entry in runs.values():
        raw = str(entry.get("workspace") or "")
        if not raw:
            continue
        found.add(raw)
        try:
            found.add(str(Path(raw).resolve()))
        except OSError:
            pass
    return found


def remove_abandoned() -> int:
    """Remove kept workspaces whose trun died without cleaning up (a crash, a power cut). Folders without the
    marker (`--keep`, `trun next`) are never touched. A folder still named in runs.json is left for
    clear_dead_runs, which keeps unpushed work and waits until the lease has ended."""
    from . import jobrun

    count = 0
    listed = _listed_workspaces()
    for marker in config.work_dir().glob("*/" + MARKER):
        try:
            pid = int(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if pid > 1 and not _running(pid):
            root = marker.parent
            try:
                resolved = str(root.resolve())
            except OSError:
                resolved = str(root)
            if str(root) in listed or resolved in listed:
                continue
            if root.is_dir() and (jobrun.workspace_has_unpushed_work(root)
                                  or str(root) in jobrun.limits.kept_roots()
                                  or resolved in jobrun.limits.kept_roots()):
                print(f"Kept leftover workspace with unpushed work: {root}")
                continue
            ws = Workspace(root)
            procs.stop_leftovers(ws.root)
            procs.remove_containers(ws.root)
            ws.remove()
            count += 1
    return count


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True
