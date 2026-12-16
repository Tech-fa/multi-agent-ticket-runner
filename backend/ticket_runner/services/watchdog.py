"""Stuck-agent checks and process control. Port of src/watchdog.php."""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any

from ..config import env_value
from .github import exec_lines, php_float, php_int, php_trim

PHP_INT_MAX = sys.maxsize


def agent_check(
    alive: bool,
    age_seconds: int,
    log_quiet_seconds: int | None,
    max_minutes: int,
    grace_seconds: int = 120,
    quiet_after: int = 300,
) -> str:
    """ok: leave the ticket alone.
    dead: the process is gone after the grace period.
    quiet: the process is alive, the ticket is at least quiet_after seconds old, and the log has not changed for
           as long. The caller stops the agent and returns the ticket to to-do.
    overrun: the process is still alive past the maximum run time."""
    if not alive:
        return "dead" if age_seconds > grace_seconds else "ok"
    if age_seconds > max_minutes * 60:
        return "overrun"
    quiet = log_quiet_seconds is None or log_quiet_seconds >= quiet_after
    if age_seconds >= quiet_after and quiet:
        return "quiet"
    return "ok"


def agent_log_excerpt(path: str, max_len: int = 500) -> str:
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        raw = b""
    raw = raw.strip(b" \t\n\r\0\x0b")
    if raw == b"":
        return ""
    if len(raw) > max_len:
        raw = raw[-max_len:]
    flat = re.sub(rb"\s+", b" ", raw)
    return flat.strip(b" \t\n\r\0\x0b").decode("utf-8", errors="replace")


def _strtotime(value: str) -> int | None:
    """strtotime() for the ISO dates the app stores. None when it cannot be read."""
    value = php_trim(value)
    if value == "":
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def stuck_reason(ticket: dict[str, Any], alive: bool, now: int, max_minutes: int, grace_seconds: int = 120) -> str | None:
    since = _strtotime(str(ticket.get("updated_at") or ""))
    age = PHP_INT_MAX if since is None else now - since
    if not alive:
        return "Cursor agent exited without reporting. See data/agent.log." if age > grace_seconds else None
    if age > max_minutes * 60:
        return f"Cursor agent was still running after {max_minutes} minutes and was stopped. See data/agent.log."
    return None


def pid_alive(pid: int) -> bool:
    if pid < 1:
        return False
    if os.path.isdir("/proc"):
        return os.path.isdir("/proc/" + str(pid))
    # kill -0: the process exists and this user may signal it.
    try:
        os.kill(pid, 0)
    except (OSError, OverflowError):
        return False
    return True


def _run_lines(argv: list[str]) -> tuple[int, list[str]]:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return 127, []
    return result.returncode, exec_lines(result.stdout)


def pid_command(pid: int) -> str | None:
    path = "/proc/" + str(pid) + "/cmdline"
    if os.access(path, os.R_OK):
        try:
            with open(path, "rb") as f:
                return f.read().replace(b"\0", b" ").decode("utf-8", errors="replace")
        except OSError:
            return ""
    code, out = _run_lines(["ps", "-p", str(pid), "-o", "command="])
    if code != 0 or not out:
        return None
    return php_trim("\n".join(out))


def pid_matches(pid: int, needle: str) -> bool:
    """True when the pid is alive and its command line contains needle."""
    if not pid_alive(pid):
        return False
    command = pid_command(pid)
    if command is None:
        return True
    return needle in command


def process_tree(pid: int) -> list[int]:
    """The pid and every process below it. Collected before anything is stopped: once a parent exits,
    its children move to init and can no longer be found from it."""
    all_pids = [pid]
    queue = [pid]
    while queue:
        parent = queue.pop(0)
        _, out = _run_lines(["pgrep", "-P", str(parent)])
        for line in out:
            child = php_int(php_trim(line))
            if child > 0 and child not in all_pids:
                all_pids.append(child)
                queue.append(child)
    return all_pids


def _kill(signal_name: str, pids: list[int]) -> None:
    try:
        subprocess.run(["kill", "-" + signal_name, *[str(p) for p in pids]], capture_output=True)
    except OSError:
        pass


def stop_process(pid: int) -> None:
    """Stop a process and everything it started, such as an agent's shells and test runs."""
    if pid < 1:
        return
    tree = process_tree(pid)
    _kill("TERM", tree)
    deadline = time.time() + 2
    while time.time() < deadline and any(pid_alive(p) for p in tree):
        time.sleep(0.1)
    left = [p for p in tree if pid_alive(p)]
    if left:
        _kill("KILL", left)


def agent_session_id(log_path: str) -> str | None:
    """The Cursor chat session the agent's stream-json log belongs to: the last session_id in its tail."""
    if not os.path.isfile(log_path):
        return None
    try:
        size = os.path.getsize(log_path)
        with open(log_path, "rb") as handle:
            read = min(size, 262144)
            handle.seek(size - read)
            tail = handle.read(max(1, read))
    except OSError:
        return None
    found = re.findall(rb'"session_id"\s*:\s*"([A-Za-z0-9-]{8,64})"', tail)
    if not found:
        return None
    return found[-1].decode("ascii")


def cursor_chats_dir() -> str:
    directory = env_value("CURSOR_CHATS_DIR", "")
    if directory != "":
        return directory
    home = os.environ.get("HOME", "")
    return (home if home != "" else "~") + "/.cursor/chats"


def cursor_chat_quiet_seconds(session: str | None, now: int, chats_dir: str | None = None) -> int | None:
    """Seconds since the Cursor chat for session last changed (its store.db, WAL or meta.json),
    or None when the chat cannot be found."""
    if session is None or session == "":
        return None
    base = (chats_dir if chats_dir is not None else cursor_chats_dir()).rstrip("/")
    dirs = sorted(d for d in glob.glob(base + "/*/" + session) if os.path.isdir(d))
    latest: int | None = None
    for directory in dirs:
        for path in [directory] + sorted(glob.glob(directory + "/*")):
            try:
                mtime = int(os.stat(path).st_mtime)
            except OSError:
                continue
            if latest is None or mtime > latest:
                latest = mtime
    return None if latest is None else max(0, now - latest)


def agent_quiet_seconds_from(log_quiet: int | None, chat_quiet: int | None) -> int | None:
    """The agent is only as quiet as its most recent sign of life: the log or the chat."""
    if log_quiet is None:
        return chat_quiet
    return log_quiet if chat_quiet is None else min(log_quiet, chat_quiet)


def parse_cpu_time(value: str) -> float:
    """ps TIME such as 0:03.15, 12:01.50 or 1-02:03:04.00, in seconds."""
    value = php_trim(value)
    days = 0
    m = re.fullmatch(r"(\d+)-(.+)", value)
    if m:
        days = int(m.group(1))
        value = m.group(2)
    seconds = 0.0
    for part in value.split(":"):
        seconds = seconds * 60 + php_float(part)
    return days * 86400 + seconds


def process_tree_cpu_seconds(pid: int) -> float | None:
    """Total CPU seconds used by the pid and every live process under it, or None when none can be read."""
    if pid < 1:
        return None
    _, out = _run_lines(["ps", "-o", "time=", "-p", ",".join(str(p) for p in process_tree(pid))])
    if not out:
        return None
    return sum(parse_cpu_time(line) for line in out)


def agent_cpu_quiet_seconds(state_path: str, pid: int, cpu: float | None, now: int, threshold: float = 5.0) -> int | None:
    """Seconds since the agent's processes last did real work: at least threshold CPU seconds between two checks.
    Tests and builds keep the CPU busy while the log and chat stay still; a hung agent uses almost none.
    The last sample is kept in state_path. Returns None until there is a sample showing work."""
    if cpu is None:
        return None
    state = None
    if os.path.isfile(state_path):
        try:
            with open(state_path, encoding="utf-8") as f:
                state = json.loads(f.read())
        except (OSError, ValueError):
            state = None
    active_at: int | None = None
    if isinstance(state, dict) and php_int(state.get("pid", 0)) == pid and state.get("cpu") is not None:
        active_at = php_int(state["active_at"]) if state.get("active_at") is not None else None
        if cpu - php_float(state["cpu"]) >= threshold:
            active_at = now
    try:
        with open(state_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"pid": pid, "cpu": float(cpu), "active_at": active_at}, separators=(",", ":")))
    except OSError:
        pass
    return None if active_at is None else max(0, now - active_at)
