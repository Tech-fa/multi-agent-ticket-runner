"""Things an agent leaves running: browsers, dev servers, watchers. Port of src/resources.php.

Only processes that can be traced to one ticket's agent run are stopped. A process counts when:
 - its command line names the run's temp folder. The agent starts with TMPDIR set to that folder, and
   browsers launched by test tools keep their profile there (--user-data-dir=...),
 - or it started after the run began and its command line names the ticket's worktree,
 - or the agent registered it with bin/resource.php and it is still the same process (same start time).
Processes of the app itself (this process, the loop, the stuck-ticket check, the web server) and
everything below them are never touched. Nothing is matched by name alone, so a person's own browser
or dev server is left alone.

migrate_resources() is not ported: the ticket_resources table is created in db.migrate().
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone

from ..config import env_value, now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value
from ..coerce import rtrim, to_int, to_str, trim
from .agent import ticket_worktree_path
from .evidence import capture_command
from .projects import list_project_documents, project_by_id
from .prverify import declared_cleanup_commands
from .tickets import load_ticket
from .watchdog import _strtotime, pid_matches, stop_process


def ticket_safe_key(key: str) -> str:
    safe = re.sub(rb"[^A-Za-z0-9._-]", b"_", key.encode()).decode()
    return safe if safe != "" else "ticket"


def ticket_tmp_root() -> str:
    """Short on purpose: Chrome puts a unix socket under TMPDIR, and socket paths are limited to about 100 characters."""
    override = os.environ.get("TICKET_TMP_ROOT", "")
    if override != "":
        return rtrim(override, "/")
    return "/tmp/tr-" + str(os.getuid())


def ticket_tmp_dir(key: str) -> str:
    return ticket_tmp_root() + "/" + ticket_safe_key(key)


def ensure_ticket_tmp_dir(key: str) -> str:
    """Create the run's temp folder and note when the run began. The earliest start is kept."""
    directory = ticket_tmp_dir(key)
    if not os.path.isdir(directory):
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        except OSError:
            raise RuntimeError("Could not create the temp folder for " + key + ".") from None
    uid = os.getuid()
    if os.stat(directory).st_uid != uid or os.stat(os.path.dirname(directory)).st_uid != uid:
        raise RuntimeError("The temp folder for " + key + " belongs to another user.")
    mark = directory + "/.ticket-runner-started"
    if not os.path.isfile(mark):
        with open(mark, "w", encoding="utf-8") as fh:
            fh.write(str(int(time.time())))
    return directory


def ticket_run_started(key: str) -> int | None:
    """When the agent run began, or None when no run is on record."""
    mark = ticket_tmp_dir(key) + "/.ticket-runner-started"
    if not os.path.isfile(mark):
        return None
    try:
        with open(mark, encoding="utf-8", errors="replace") as fh:
            value = to_int(trim(fh.read()))
    except OSError:
        value = 0
    return value if value > 0 else None


def ticket_tmp_spellings(key: str) -> list[str]:
    """The temp folder as a command line may spell it. On macOS /tmp is a link to /private/tmp."""
    directory = ticket_tmp_dir(key)
    found = [directory]
    if os.path.exists(directory):
        found.append(os.path.realpath(directory))
    if directory.startswith("/tmp/"):
        found.append("/private" + directory)
    if directory.startswith("/private/tmp/"):
        found.append(directory[8:])
    return list(dict.fromkeys(found))


def ticket_worktree_dirs(db: Connection, key: str) -> list[str]:
    """Worktrees this ticket runs in: the project checkout and the Cypress checkout."""
    project_id = to_int(fetch_value(db, "SELECT project_id FROM tickets WHERE ticket_key = :key", {"key": key}))
    repos: list[str] = []
    project = project_by_id(db, project_id) if project_id > 0 else None
    if isinstance(project, dict):
        repos.append(to_str(project["directory"]))
        repos.append(to_str(project.get("cypress_directory") or ""))
    dirs = [ticket_worktree_path(repo, key) for repo in repos if repo != ""]
    return list(dict.fromkeys(dirs))


def command_names_path(command: str, directory: str) -> bool:
    """True when command names directory as a whole path, not as the start of a longer name."""
    return re.search(re.escape(rtrim(directory, "/")) + r"(/|\s|$)", command, re.ASCII) is not None


_PS_LINE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\w{3}\s+\w{3}\s+\d+\s+\d+:\d+:\d+\s+\d{4})\s+(.*)$", re.ASCII)


def _linux_boot_time() -> float | None:
    """When this machine booted, on the wall clock, to the millisecond. Linux's own btime (/proc/stat, what ps
    adds a process's age to) is a whole second and drifts from the wall clock, notably on VMs: a process started
    after a ticket's run could look a second or more older than it is."""
    if not sys.platform.startswith("linux") or not hasattr(time, "CLOCK_BOOTTIME"):
        return None
    try:
        return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    except OSError:
        return None


def _linux_started(pid: int, boot: float, hz: int) -> int | None:
    """A process's start (unix time, whole seconds) from /proc/<pid>/stat: starttime is in clock ticks since boot."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            stat = fh.read()
        # The command name (field 2) is in parentheses and may contain spaces: fields after it start at 3.
        ticks = int(stat[stat.rindex(")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None
    return int(boot + ticks / hz)


def process_table() -> dict[int, dict]:
    """Every process: pid -> {ppid, started (unix time), command}. On Linux the start comes from /proc against a
    precise boot time (see _linux_boot_time); elsewhere from ps, which reads the wall clock."""
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    try:
        done = subprocess.run(
            ["ps", "axww", "-o", "pid=,ppid=,lstart=,command="],
            capture_output=True,
            env=env,
        )
    except OSError:
        return {}
    rows: dict[int, dict] = {}
    for line in done.stdout.decode("utf-8", errors="replace").split("\n"):
        line = line.rstrip(" \t\n\r\0\x0b")
        m = _PS_LINE.match(line)
        if m is None:
            continue
        try:
            started = int(
                datetime.strptime(re.sub(r"\s+", " ", m.group(3)), "%a %b %d %H:%M:%S %Y")
                .replace(tzinfo=timezone.utc)
                .timestamp()
            )
        except ValueError:
            started = 0
        rows[int(m.group(1))] = {"ppid": int(m.group(2)), "started": started, "command": m.group(4)}
    boot = _linux_boot_time()
    if boot is not None:
        try:
            hz = int(os.sysconf("SC_CLK_TCK"))
        except (ValueError, OSError):
            hz = 0
        if hz > 0:
            for pid, row in rows.items():
                precise = _linux_started(pid, boot, hz)
                if precise is not None:
                    row["started"] = precise
    return rows


def app_owned_pids(table: dict[int, dict]) -> dict[int, bool]:
    """Pids that belong to the app itself: this process and its parents, the loop, the stuck-ticket
    check and the web server, with everything they started."""
    from .runner import app_server_pid, runner_pid_path, unstick_pid_path

    roots: list[int] = []
    me = os.getpid()
    roots.append(me)
    pid = me
    # Parents of this process: the shell or agent that ran it.
    i = 0
    while i < 64 and pid in table and table[pid]["ppid"] > 1:
        pid = table[pid]["ppid"]
        roots.append(pid)
        i += 1
    for path in (runner_pid_path(), unstick_pid_path()):
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                roots.append(to_int(trim(fh.read())))
    roots.append(app_server_pid())
    children: dict[int, list[int]] = {}
    for child, row in table.items():
        children.setdefault(row["ppid"], []).append(child)
    owned: dict[int, bool] = {}
    queue = [p for p in roots if p > 1]
    while queue:
        pid = queue.pop(0)
        if pid in owned:
            continue
        owned[pid] = True
        queue.extend(children.get(pid, []))
    return owned


def ticket_resource_processes(db: Connection, key: str, table: dict[int, dict] | None = None) -> list[dict]:
    """The processes this ticket's agent left behind, with the reason each one counts."""
    if table is None:
        table = process_table()
    owned = app_owned_pids(table)
    tmp = ticket_tmp_spellings(key)
    worktrees = ticket_worktree_dirs(db, key)
    since = ticket_run_started(key)
    found: dict[int, str] = {}
    for pid, row in table.items():
        if pid <= 1 or pid in owned:
            continue
        if any(command_names_path(row["command"], d) for d in tmp):
            found[pid] = "uses the run temp folder"
            continue
        if since is not None and row["started"] >= since:
            if any(command_names_path(row["command"], d) for d in worktrees):
                found[pid] = "runs in the ticket worktree"
                continue
    for res in fetch_all(
        db, "SELECT pid, started, label FROM ticket_resources WHERE ticket_key = :key AND cleaned_at = ''", {"key": key}
    ):
        pid = to_int(res["pid"])
        # Same pid and same start time: still the process the agent registered, not a reused pid. Within a second:
        # the web server and the worker each measure the boot time (_linux_boot_time) and can round apart.
        if pid in table and pid not in owned and pid not in found and abs(table[pid]["started"] - to_int(res["started"])) <= 1:
            label = trim(to_str(res["label"]))
            found[pid] = "registered by the agent" + ("" if label == "" else ": " + label)
    return [{"pid": pid, "reason": reason, "command": table[pid]["command"]} for pid, reason in found.items()]


def register_ticket_resource(db: Connection, key: str, pid: int, label: str) -> None:
    """Record a process the agent started. Refuses a process that was running before this ticket's run began."""
    ticket = load_ticket(db, key)
    if to_str(ticket["status"]) != "in_progress":
        raise ValueError("Only a ticket in progress can register what it started.")
    table = process_table()
    if pid <= 1 or pid not in table:
        raise ValueError("No process " + str(pid) + " is running.")
    since = ticket_run_started(key)
    if since is not None and table[pid]["started"] < since:
        raise ValueError("Process " + str(pid) + " was running before this ticket started. Register only what you started.")
    # This script and its parents (the agent and its shell) end on their own.
    up = os.getpid()
    i = 0
    while i < 64 and up > 1:
        if up == pid:
            raise ValueError("Process " + str(pid) + " is the agent or one of its own shells. Register the process you started.")
        up = table[up]["ppid"] if up in table else 0
        i += 1
    label = trim(re.sub(r"\s+", " ", label, flags=re.ASCII))
    db.execute(
        """INSERT INTO ticket_resources (ticket_key, pid, started, command, label, created_at)
         VALUES (:key, :pid, :started, :command, :label, :now)""",
        {
            "key": key,
            "pid": pid,
            "started": table[pid]["started"],
            "command": table[pid]["command"].encode()[:1000].decode("utf-8", errors="ignore"),
            "label": label.encode()[:200].decode("utf-8", errors="ignore"),
            "now": now_iso(),
        },
    )


def remove_tree(directory: str) -> None:
    if not os.path.isdir(directory) or os.path.islink(directory):
        if os.path.islink(directory) or os.path.isfile(directory):
            try:
                os.unlink(directory)
            except OSError:
                pass
        return
    try:
        names = os.listdir(directory)
    except OSError:
        names = []
    for name in names:
        remove_tree(directory + "/" + name)
    try:
        os.rmdir(directory)
    except OSError:
        pass


def cleanup_ticket_resources(db: Connection, key: str, dry_run: bool = False) -> list[dict]:
    """Stop what the ticket's agent left running and remove its temp folder.
    Returns what was found (and stopped unless dry_run)."""
    found = ticket_resource_processes(db, key)
    if dry_run:
        return found
    for item in found:
        stop_process(item["pid"])
    db.execute(
        "UPDATE ticket_resources SET cleaned_at = :now WHERE ticket_key = :key AND cleaned_at = ''",
        {"now": now_iso(), "key": key},
    )
    run_ticket_cleanup_commands(db, key)
    directory = ticket_tmp_dir(key)
    if directory.startswith(ticket_tmp_root() + "/") and os.path.isdir(directory):
        remove_tree(directory)
    return found


def tickets_with_resources(db: Connection) -> list[str]:
    """Tickets with something to clean: a temp folder on disk or a registered process not yet cleaned."""
    keys: dict[str, bool] = {}
    for directory in sorted(glob.glob(glob.escape(ticket_tmp_root()) + "/*")):
        if os.path.isdir(directory):
            keys[os.path.basename(directory)] = True
    for row in fetch_all(db, "SELECT DISTINCT ticket_key FROM ticket_resources WHERE cleaned_at = ''"):
        keys[ticket_safe_key(to_str(row["ticket_key"]))] = True
    return list(keys)


def sweep_ticket_resources(db: Connection, grace_seconds: int = 120) -> str:
    """Clean up after every ticket that has left In progress. A ticket whose agent is still exiting
    (it reported within the last 2 minutes) waits for the next pass. Returns a short status line."""
    from .runner import ticket_agent_file

    notes: list[str] = []
    for safe in tickets_with_resources(db):
        ticket = fetch_one(db, "SELECT ticket_key, status, updated_at FROM tickets WHERE ticket_key = :key", {"key": safe})
        key = to_str(ticket["ticket_key"]) if ticket else safe
        if ticket and to_str(ticket["status"]) == "in_progress":
            continue
        if ticket:
            pid_path = ticket_agent_file(key, "pid")
            agent = 0
            if os.path.isfile(pid_path):
                with open(pid_path, encoding="utf-8", errors="replace") as fh:
                    agent = to_int(trim(fh.read()))
            since = _strtotime(to_str(ticket["updated_at"]))
            recent = since is not None and time.time() - since < grace_seconds
            if recent and pid_matches(agent, os.path.basename(env_value("AGENT_BIN", "agent"))):
                continue
        try:
            found = cleanup_ticket_resources(db, key)
        except Exception:  # noqa: BLE001 - PHP catches Throwable
            notes.append(key + " cleanup error")
            continue
        if found:
            notes.append("cleaned " + key + " (" + str(len(found)) + ")")
    return ", ".join(notes)


def run_ticket_cleanup_commands(db: Connection, key: str) -> None:
    """Run the project's declared cleanup commands for a ticket, such as dropping the ticket's database copy.
    Runs once per ticket run: a marker in the agents folder stops the sweep repeating it."""
    from .runner import ticket_agent_file

    project_id = to_int(fetch_value(db, "SELECT project_id FROM tickets WHERE ticket_key = :key", {"key": key}) or 0)
    project = project_by_id(db, project_id) if project_id > 0 else None
    if not isinstance(project, dict) or to_str(project["directory"]) == "" or not os.path.isdir(to_str(project["directory"])):
        return
    commands = declared_cleanup_commands(
        [to_str(doc["body"]) for doc in list_project_documents(db, project_id, "skill")]
    )
    if not commands:
        return
    marker = ticket_agent_file(key, "cleaned")
    started = ticket_run_started(key)
    if os.path.isfile(marker) and (started is None or int(os.path.getmtime(marker)) >= started):
        return
    for command in commands:
        result = capture_command(to_str(project["directory"]), command.replace("{key}", shlex.quote(key)), 300)
        if to_int(result["code"]) != 0:
            print(
                "ticket cleanup for " + key + " failed (" + str(to_int(result["code"])) + "): "
                + to_str(result["stderr"]).encode()[-400:].decode("utf-8", errors="ignore"),
                file=sys.stderr,
            )
    try:  # @touch(): no folders are created.
        with open(marker, "a"):
            pass
        os.utime(marker, None)
    except OSError:
        pass
