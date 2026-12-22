"""The ticket flow: claim, start agents, watch them, send runner failures back. Port of src/runner.php.

Process model (plan, phase 1): there is no background loop started from a web request any more. One
long-running `ticket-runner worker` process (ticket_runner/worker.py) calls run_once every
RUNNER_INTERVAL_SECONDS and the unstick duties (recover_stuck_runner) every UNSTICK_INTERVAL_SECONDS.
Start and Stop on a project only flip projects.runner_on (0 off, 1 on, 2 stopping).

The worker writes its pid to runner_pid_path() and a heartbeat to runner_beat_path(), so
runner_pid_path() still names the app's own process (resources.app_owned_pids never stops it).

Dropped with the old process model: runner_log_path, runner_scope_version, runner_stamp_*,
runner_write_stamp, runner_owns_pid, pid_is_runner, app_server_gone, owner_path, write_owner,
owned_by_other_server, background_command, server_session_path, begin_server_session, runner_sleep,
start_runner, stop_runner, unstick_log_path, unstick_alive, start_unstick.
runner_alive is kept as a small shim: true while the worker is alive and beating.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Any

from ..config import app_root, data_dir, env_value
from ..db import Connection, fetch_all, fetch_value
from ..coerce import get, to_int, to_str, trim
from .agent import agent_config, prepare_ticket_worktree, start_agent
from .drafts import draft_once, stop_running_drafts
from .github import exec_lines
from .projects import (
    REPO_PROJECTS_SQL,
    active_project_ids,
    legacy_project_ids,
    agent_config_for_project,
    project_by_id,
    project_ids_in_states,
    set_project_runner,
    set_project_runner_state,
)
from .resources import ensure_ticket_tmp_dir, sweep_ticket_resources
from .review import review_once
from .tickets import (
    claim_next_ticket,
    find_attachment,
    list_ticket_attachments,
    load_ticket,
    report_ticket,
    requeue_ticket,
    return_quiet_ticket,
    stop_running_ticket,
    ticket_max_minutes,
)
from .watchdog import (
    PHP_INT_MAX,
    _strtotime,
    agent_check,
    agent_cpu_quiet_seconds,
    agent_log_excerpt,
    agent_quiet_seconds_from,
    agent_session_id,
    cursor_chat_quiet_seconds,
    pid_alive,
    pid_matches,
    process_tree_cpu_seconds,
    stop_process,
    stuck_reason,
)
from .workitems import list_epics, ticket_spec, work_item_meta


# --- the worker's files --------------------------------------------------------------------------------

def runner_pid_path() -> str:
    override = os.environ.get("RUNNER_PID_PATH", "")
    if override != "":
        return override
    return data_dir() + "/runner.pid"


def runner_beat_path() -> str:
    override = os.environ.get("RUNNER_BEAT_PATH", "")
    if override != "":
        return override
    return data_dir() + "/runner.beat"


def runner_touch_beat() -> None:
    path = runner_beat_path()
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(int(time.time())))
    except OSError:
        return


def runner_beat_age(now: int) -> int | None:
    """Seconds since the worker last showed it was still looping, or None when it has never reported."""
    path = runner_beat_path()
    if not os.path.isfile(path):
        return None
    try:
        return now - int(os.path.getmtime(path))
    except OSError:
        return None


def runner_recovery_action(alive: bool, beat_age: int | None, projects_active: bool, silence: int = 300) -> str:
    """What to do with the checker process.
    restart: it is alive but has not looped for silence seconds.
    start: projects are running and the process is gone.
    stop: it is stuck and nothing is running.

    Kept from the PHP for the board and for systemd-style supervision. The worker itself does not restart
    or start processes: a supervisor does (see worker.py)."""
    stale = beat_age is None or beat_age >= silence
    if alive and stale:
        return "restart" if projects_active else "stop"
    if not alive and projects_active:
        return "start"
    return "none"


def runner_interval() -> int:
    value = to_int(env_value("RUNNER_INTERVAL_SECONDS", "60"))
    return 60 if value < 1 else value


def unstick_interval() -> int:
    value = to_int(env_value("UNSTICK_INTERVAL_SECONDS", "300"))
    return 300 if value < 1 else value


def unstick_pid_path() -> str:
    """Kept for resources.app_owned_pids. The unstick duties run inside the worker, which does not write it."""
    override = os.environ.get("UNSTICK_PID_PATH", "")
    if override != "":
        return override
    return data_dir() + "/unstick.pid"


def _read_pid(path: str) -> int:
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return to_int(trim(fh.read()))
    except OSError:
        return 0


def worker_pid() -> int:
    """The pid in runner_pid_path(), or 0."""
    return _read_pid(runner_pid_path())


def runner_alive(pid_path: str | None = None, silence: int = 300) -> bool:
    """Compat shim. True when the worker named in the pid file is alive and has looped within silence seconds."""
    pid = _read_pid(pid_path if pid_path is not None else runner_pid_path())
    if not pid_alive(pid):
        return False
    age = runner_beat_age(int(time.time()))
    return age is not None and age < silence


def app_server_pid() -> int:
    """The web server process, when one is told to the app (TICKET_RUNNER_SERVER_PID), else 0.
    Its process tree is never stopped by the resource cleanup."""
    return max(0, to_int(os.environ.get("TICKET_RUNNER_SERVER_PID", "0") or 0))


# --- agents and projects ----------------------------------------------------------------------------------

def stop_all_agents(db: Connection, reason: str) -> str:
    """Stop every agent: ticket agents put their ticket back in todo with reason, draft agents requeue.
    Returns a status line."""
    # Only the server's own agents: a GitHub project's tickets are worked on people's machines.
    keys = [r["ticket_key"] for r in fetch_all(
        db, "SELECT ticket_key FROM tickets WHERE status = 'in_progress' AND project_id NOT IN " + REPO_PROJECTS_SQL + " ORDER BY id")]
    notes: list[str] = []
    for key in keys:
        try:
            stop_running_ticket(db, to_str(key), reason)
            notes.append(to_str(key) + " stopped")
        except Exception as e:  # noqa: BLE001 - PHP catches Throwable
            notes.append(to_str(key) + " not stopped: " + str(e))
    try:
        drafts = stop_running_drafts(db)
        if drafts > 0:
            notes.append(str(drafts) + " draft" + ("" if drafts == 1 else "s") + " requeued")
    except Exception as e:  # noqa: BLE001
        notes.append("drafts not stopped: " + str(e))
    return "no agents running" if not notes else ", ".join(notes)


def worker_takeover(db: Connection) -> str:
    """What a new worker does first (it replaces begin_server_session): every project is turned off and the
    agents a previous worker left are stopped, so nothing runs until a project is started again."""
    from ..config import now_iso

    # A GitHub project keeps running: its agents are on people's machines, not in this process.
    db.execute("UPDATE projects SET runner_on = 0, updated_at = :now WHERE runner_on <> 0 AND github_repo = ''", {"now": now_iso()})
    return stop_all_agents(db, "Stopped because the app was restarted.")


def start_project(db: Connection, project_id: int) -> None:
    """Turn the project on. The worker claims its tickets on its next tick."""
    set_project_runner(db, project_id, True)


def project_in_progress_count(db: Connection, project_id: int) -> int:
    return to_int(fetch_value(
        db, "SELECT COUNT(*) FROM tickets WHERE project_id = :id AND status = 'in_progress'", {"id": project_id}
    ))


def stop_project(db: Connection, project_id: int) -> None:
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    # A ticket already with the agent finishes. Nothing new is claimed.
    if project_in_progress_count(db, project_id) > 0:
        set_project_runner_state(db, project_id, 2)
        return
    set_project_runner_state(db, project_id, 0)


def settle_stopping_projects(db: Connection) -> None:
    """A stopping project with no ticket in progress is stopped."""
    for id in project_ids_in_states(db, [2]):
        if project_in_progress_count(db, id) == 0:
            set_project_runner_state(db, id, 0)


def reconcile_runner(db: Connection) -> None:
    """What the board runs on every load. Settles stopping projects, and raises when projects are on but no
    worker is running, so the board can say why nothing moves."""
    settle_stopping_projects(db)
    if active_project_ids(db) == []:
        return
    if not runner_alive():
        raise RuntimeError("The worker is not running. Start it with `ticket-runner worker`.")


# --- unstick ------------------------------------------------------------------------------------------------

def recover_stuck_runner(db: Connection) -> str:
    """The checks that run beside the ticket loop: a dead or silent agent is handled, what finished
    tickets left running is cleaned up, and the runner's own failures go back to to-do.

    The PHP version also restarted a loop process that had stopped beating. The worker is one process, so
    that part is left to its supervisor (systemd Restart=)."""
    notes: list[str] = []
    try:
        watch = watch_once(db)
        if watch != "nothing in progress":
            notes.append(watch)
    except Exception:  # noqa: BLE001
        notes.append("watch error")
    try:
        cleaned = sweep_ticket_resources(db)
        if cleaned != "":
            notes.append(cleaned)
    except Exception:  # noqa: BLE001
        notes.append("cleanup error")
    returned = release_runner_blocks(db)
    if returned != "":
        notes.append(returned)
    return "ok" if not notes else "; ".join(notes)


def runner_fault_note(note: str) -> bool:
    """True when the blocked note is a failure of this runner, not a question for a person."""
    if "Sent back by the checker" in note:
        return False
    for part in (
        "No agent log was written",
        "Cursor agent exited without reporting",
        "Cursor agent did not start",
        "The agent start did not return",
        "Could not store the agent log",
        "Cursor agent was still running after",
    ):
        if part in note:
            return True
    return False


def _count_checker_return(db: Connection, key: str) -> None:
    db.execute(
        "UPDATE tickets SET checker_returns = COALESCE(checker_returns, 0) + 1 WHERE ticket_key = :key", {"key": key}
    )


def release_runner_blocks(db: Connection) -> str:
    """Put blocked tickets back to to-do when the checker can repair the failure. One automatic return each."""
    from .agent import dirty_directory_ticket_key, repair_dirty_ticket_checkout

    rows = fetch_all(db, "SELECT * FROM tickets WHERE status = 'need_help' AND project_id NOT IN " + REPO_PROJECTS_SQL)
    keys: list[str] = []
    for row in rows:
        note = to_str(get(row, "help_note", ""))
        returns = to_int(get(row, "checker_returns", 0))
        key = to_str(row["ticket_key"])
        dirty_key = dirty_directory_ticket_key(note)
        if dirty_key == key and returns < 2:
            action = repair_dirty_ticket_checkout(db, row)
            if action == "":
                continue
            answer = (
                "Sent back by the checker. Uncommitted changes that do not belong to this ticket were stashed. Start the ticket over. Do not restore that stash."
                if action == "stashed"
                else "Sent back by the checker. Uncommitted work that belongs to this ticket was committed. Continue the existing branch and pull request. Do not start the ticket over. Fix only the failure described above."
            )
            requeue_ticket(db, key, answer)
            _count_checker_return(db, key)
            keys.append(key)
            continue
        if returns >= 1:
            continue
        if not runner_fault_note(note):
            continue
        requeue_ticket(
            db, key,
            "Sent back by the checker. Continue the existing branch and pull request. Do not start the ticket over. Fix only the failure described above.",
        )
        _count_checker_return(db, key)
        keys.append(key)
    return "" if not keys else "sent back " + ", ".join(keys)


# --- chat -----------------------------------------------------------------------------------------------------

_NEWLINE = re.compile(r"\r\n|[\n\r\x0b\x0c\x85]")


def _decode_array(line: str) -> Any:
    """json_decode($line, true), keeping only arrays (dict or list). Anything else is None."""
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, (dict, list)) else None


def ticket_chat_entries(raw: str) -> list[dict[str, str]]:
    from .log_scrub import scrub_host_paths

    entries: list[dict[str, str]] = []
    for line in _NEWLINE.split(raw):
        line = trim(line)
        if line == "":
            continue
        data = _decode_array(line)
        if data is None:
            if entries and entries[-1]["role"] == "note":
                entries[-1]["text"] += "\n" + line
            else:
                entries.append({"role": "note", "text": line})
            continue
        if not isinstance(data, dict):
            continue
        type_ = to_str(get(data, "type", ""))
        if type_ in ("assistant", "user"):
            message = data.get("message")
            text = chat_message_text(data if message is None else message)
            if text != "":
                entries.append({"role": "you" if type_ == "user" else "agent", "text": text})
            continue
        if type_ == "tool_call":
            entries.append({"role": "tool", "text": chat_tool_label(data)})
            continue
        if type_ == "result":
            text = trim(to_str(get(data, "result", "")))
            if text != "":
                entries.append({"role": "agent", "text": text})
    if len(entries) > 400:
        entries = entries[-400:]
        entries.insert(0, {"role": "note", "text": "Earlier messages are still in the log file. Showing the latest 400."})
    for entry in entries:
        entry["text"] = scrub_host_paths(entry["text"])
    return entries


def chat_message_text(message: Any) -> str:
    if isinstance(message, str):
        return trim(message)
    if isinstance(message, list):
        message = dict(enumerate(message))
    if not isinstance(message, dict):
        return ""
    parts = message.get("content")
    if isinstance(parts, str):
        return trim(parts)
    if isinstance(parts, dict):
        parts = list(parts.values())
    if not isinstance(parts, list):
        return trim(to_str(get(message, "text", "")))
    bits: list[str] = []
    for part in parts:
        if isinstance(part, str):
            bits.append(part)
            continue
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            bits.append(part["text"])
    return trim("\n".join(bits))


def chat_tool_label(event: dict) -> str:
    call = event.get("tool_call")
    if call is None:
        call = event.get("toolCall")
    if isinstance(call, list):
        return "Tool"  # list keys are ints, never a tool name
    if not isinstance(call, dict):
        return "Tool"
    for name, body in call.items():
        if not isinstance(name, str) or re.fullmatch(r"-?[1-9][0-9]*|0", name):
            continue  # PHP turns numeric keys into ints
        label = re.sub(r"ToolCall$", "", name)
        args: Any = []
        if isinstance(body, dict):
            args = body.get("args")
            if args is None:
                args = body.get("arguments")
            if args is None:
                args = []
        hint = ""
        if isinstance(args, dict):
            for field in ("command", "path", "file_path", "target_file"):
                value = args.get(field)
                if isinstance(value, str) and value != "":
                    hint = value
                    break
        from .log_scrub import scrub_host_paths

        hint = scrub_host_paths(hint)
        if len(hint.encode()) > 180:
            hint = hint.encode()[:180].decode("utf-8", errors="ignore") + "..."
        return label if hint == "" else label + " " + hint
    return "Tool"


def ticket_agent_file(key: str, suffix: str) -> str:
    safe = re.sub(rb"[^A-Za-z0-9._-]", b"_", key.encode()).decode()
    if safe == "":
        safe = "ticket"
    return data_dir() + "/agents/" + safe + "." + suffix


# --- watching agents ----------------------------------------------------------------------------------------

def watch_once(db: Connection) -> str:
    """Mark a dead or overrun in-progress ticket need_help. Returns a short status line."""
    rows = fetch_all(db, "SELECT * FROM tickets WHERE status = 'in_progress' AND project_id NOT IN " + REPO_PROJECTS_SQL
                     + " ORDER BY updated_at ASC, id ASC")
    if not rows:
        return "nothing in progress"
    notes: list[str] = []
    only_one = len(rows) == 1
    for ticket in rows:
        try:
            notes.append(watch_ticket(db, ticket, only_one))
        except Exception:  # noqa: BLE001
            notes.append(to_str(ticket["ticket_key"]) + " unchanged")
    return ", ".join(notes)


def watch_ticket(db: Connection, ticket: dict, only_one: bool) -> str:
    key = to_str(ticket["ticket_key"])
    pid_path = ticket_agent_file(key, "pid")
    if not os.path.isfile(pid_path) and only_one:
        pid_path = data_dir() + "/agent.pid"
    pid = _read_pid(pid_path)
    alive = pid_matches(pid, os.path.basename(env_value("AGENT_BIN", "agent")))
    now = int(time.time())
    since = _strtotime(to_str(get(ticket, "updated_at", "")))
    age = PHP_INT_MAX if since is None else now - since
    log_path = ticket_agent_file(key, "log")
    log_quiet: int | None = None
    if os.path.isfile(log_path):
        try:
            log_quiet = now - int(os.path.getmtime(log_path))
        except OSError:
            log_quiet = None
    # A long tool call can leave the log still while the Cursor chat keeps changing.
    log_quiet = agent_quiet_seconds_from(log_quiet, cursor_chat_quiet_seconds(agent_session_id(log_path), now))
    # Neither changes while a long test or build runs, so busy CPU in the agent's processes counts too.
    if alive:
        log_quiet = agent_quiet_seconds_from(
            log_quiet,
            agent_cpu_quiet_seconds(ticket_agent_file(key, "cpu"), pid, process_tree_cpu_seconds(pid), now),
        )
    max_minutes = ticket_max_minutes(ticket)
    quiet_after = agent_quiet_seconds()
    check = agent_check(alive, age, log_quiet, max_minutes, 120, quiet_after)
    if check == "ok":
        if to_str(get(ticket, "help_note", "")).startswith("Agent check:"):
            db.execute(
                "UPDATE tickets SET help_note = '' WHERE ticket_key = :key AND status = 'in_progress'", {"key": key}
            )
        return key + " ok"
    if check == "quiet":
        return return_quiet_agent(db, ticket, pid, log_path, quiet_after)
    if alive:
        stop_process(pid)
    tail = agent_log_excerpt(log_path)
    if not alive:
        note = (
            "Cursor agent exited without reporting. No agent log was written."
            if tail == ""
            else "Cursor agent exited without reporting. Last log: " + tail
        )
    else:
        reason = stuck_reason(ticket, True, now, max_minutes)
        note = reason if reason is not None else (
            "Cursor agent was still running after " + str(max_minutes) + " minutes and was stopped."
        )
        if tail != "":
            note += " Last log: " + tail
    report_ticket(db, key, "need_help", [], note)
    return key + " need_help"


def agent_quiet_seconds() -> int:
    """Seconds without a log line or chat change before a live agent is stopped and its ticket returned to to-do."""
    value = to_int(env_value("AGENT_QUIET_SECONDS", "300"))
    return 300 if value < 60 else value


def agent_quiet_retries() -> int:
    """How many times a silent agent's ticket goes back to to-do before it is blocked instead."""
    value = to_int(env_value("AGENT_QUIET_RETRIES", "3"))
    return 3 if value < 0 else value


def agent_help_attempts() -> int:
    """How many agents try a stuck ticket (each one's need-help note goes to the next) before it is blocked for a
    person: the project's owners or whoever's agent ran it. AGENT_HELP_ATTEMPTS, default 3; 1 blocks at once."""
    value = to_int(env_value("AGENT_HELP_ATTEMPTS", "3"))
    return 3 if value < 1 else value


def return_quiet_agent(db: Connection, ticket: dict, pid: int, log_path: str, quiet_after: int) -> str:
    """Stop a live agent that has written nothing for quiet_after seconds. The ticket goes back to to-do
    so the runner picks it up again on the same branch. After AGENT_QUIET_RETRIES returns it is blocked."""
    key = to_str(ticket["ticket_key"])
    stop_process(pid)
    minutes = int(_php_round(quiet_after / 60))
    tail = agent_log_excerpt(log_path)
    returns = to_int(get(ticket, "quiet_returns", 0))
    if returns >= agent_quiet_retries():
        note = (
            "The agent was stopped " + str(returns + 1)
            + f" times for writing nothing to its log or chat and using almost no CPU for {minutes} minutes. It needs a person to look."
        )
        if tail != "":
            note += " Last log: " + tail
        report_ticket(db, key, "need_help", [], note)
        return key + " need_help"
    # Keep earlier notes and answers so the next run still sees them. A legacy "Agent check:" note is dropped.
    previous = trim(to_str(get(ticket, "help_note", "")))
    if previous.startswith("Agent check:"):
        previous = ""
    stop = (
        f"Stopped by the checker: the agent wrote nothing to its log or chat and used almost no CPU for {minutes} minutes. "
        "Continue the existing branch and pull request. Do not start the ticket over. "
        "Avoid commands that run for minutes without output."
    )
    if tail != "":
        stop += " Last log: " + tail
    return_quiet_ticket(db, key, stop if previous == "" else previous + "\n\n" + stop)
    return key + " sent back (quiet)"


def _php_round(value: float) -> float:
    """PHP round(): halves go away from zero."""
    import math

    return math.floor(value + 0.5) if value >= 0 else -math.floor(-value + 0.5)


# --- running tickets ----------------------------------------------------------------------------------------

def ticket_attachment_files(db: Connection, key: str) -> list[dict[str, str]]:
    directory = data_dir() + "/attachments"
    files: list[dict[str, str]] = []
    for row in list_ticket_attachments(db, key):
        found = find_attachment(db, to_int(row["id"]), directory)
        if found is None:
            continue
        files.append({"filename": to_str(found["filename"]), "path": to_str(found["path"])})
    return files


def run_once(db: Connection, project_ids: list[int] | None = None) -> str:
    """One pass: drafts, then tickets. None checks every project; the worker passes the running ones.
    Only projects without a GitHub repository: the others are worked through the jobs API."""
    project_ids = legacy_project_ids(db, project_ids)
    # A draft agent only reads (plan mode), so it runs beside a ticket agent. Its errors never stop tickets.
    try:
        draft = draft_once(db, project_ids)
    except Exception as e:  # noqa: BLE001
        draft = "draft error: " + str(e)
    line = run_ticket_once(db, project_ids)
    return line if draft == "" else draft + "; " + line


def run_ticket_once(db: Connection, project_ids: list[int] | None = None) -> str:
    watch = watch_once(db)
    # Before claiming: a ticket the watch just sent back is cleaned before it runs again.
    try:
        cleaned = sweep_ticket_resources(db)
    except Exception:  # noqa: BLE001
        cleaned = "cleanup error"
    review = review_once(db, None, project_ids)
    started: list[str] = []
    problems: list[str] = []
    for _ in range(32):
        ticket = claim_next_ticket(db, project_ids)
        if ticket is None:
            break
        key = to_str(ticket["ticket_key"])
        try:
            ticket["attachments"] = ticket_attachment_files(db, key)
            project_id = to_int(get(ticket, "project_id", 0))
            spec = ticket_spec(ticket)
            if spec is not None:
                epics = list_epics(db, project_id)
                ticket["work_item"] = {
                    "spec": spec,
                    "epic": epics.get(to_str(get(ticket, "epic", ""))),
                    "meta": work_item_meta(db, project_id),
                }
            project = project_by_id(db, project_id) if project_id > 0 else None
            if to_str(get(ticket, "bug_of", "")) != "":
                ticket["bug_ref"] = bug_reference(db, to_str(ticket["bug_of"]), project)
            config = agent_config_for_project(db, project) if project is not None else agent_config()
            if project is not None and to_str(project["directory"]) != "" and os.path.isdir(to_str(project["directory"])):
                config["repo_path"] = prepare_ticket_worktree(to_str(project["directory"]), to_str(project["base_branch"]), key)
                cypress = to_str(get(config, "cypress_path", ""))
                if cypress != "" and os.path.isdir(cypress):
                    config["cypress_path"] = prepare_ticket_worktree(cypress, to_str(project["base_branch"]), key)
            config["pid_path"] = ticket_agent_file(key, "pid")
            config["log_path"] = ticket_agent_file(key, "log")
            config["tmp_dir"] = ensure_ticket_tmp_dir(key)
            start_agent(config, ticket)
            started.append("started " + key)
        except Exception as e:  # noqa: BLE001
            try:
                report_ticket(db, key, "need_help", [], "Cursor agent did not start: " + str(e))
            except Exception:  # noqa: BLE001
                pass  # The original start error is the one to surface.
            problems.append(key + " need_help")
    bits: list[str] = []
    if watch != "nothing in progress":
        bits.append(watch)
    if cleaned != "":
        bits.append(cleaned)
    if review != "":
        bits.append(review)
    bits.extend(started)
    bits.extend(problems)
    return "nothing to run" if not bits else "; ".join(bits)


def bug_reference(db: Connection, key: str, project: dict | None) -> dict | None:
    """What the agent fixing a bug needs from the ticket the bug is in: its spec, pull requests, notes,
    test evidence, its agent log and how to see its changes. None when the ticket is gone."""
    try:
        ref = load_ticket(db, key)
    except Exception:  # noqa: BLE001
        return None
    log = ticket_agent_file(key, "log")
    last_words: list[str] = []
    if os.path.isfile(log):
        try:
            size = os.path.getsize(log)
            with open(log, "rb") as fh:
                read = min(size, 2000000)
                fh.seek(size - read)
                raw = fh.read(max(1, read)).decode("utf-8", errors="replace")
        except OSError:
            raw = None
        if raw is not None:
            for entry in reversed(ticket_chat_entries(raw)):
                if entry.get("role") == "agent" and trim(to_str(entry["text"])) != "":
                    last_words.append(trim(to_str(entry["text"])))
                    if len(last_words) == 3:
                        break
            last_words.reverse()
    repo = to_str(get(project, "directory", "")) if isinstance(project, dict) else ""
    base = to_str(get(project, "base_branch", "main")) if isinstance(project, dict) else "main"
    commits: list[str] = []
    if repo != "" and os.path.isdir(repo):
        try:
            done = subprocess.run(
                ["git", "-C", repo, "log", "--oneline", "-n", "20", "--fixed-strings", "--grep=" + key, "origin/" + base],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            commits = exec_lines(done.stdout)
        except (OSError, subprocess.TimeoutExpired):
            commits = []
    return {
        "key": key,
        "summary": to_str(ref["summary"]),
        "status": to_str(ref["status"]),
        "description": to_str(ref["description"]),
        "spec": to_str(get(ref, "spec", "")),
        "pr_urls": [u for u in re.split(r"\s+", trim(to_str(get(ref, "pr_urls", "")))) if u != ""],
        "help_note": to_str(get(ref, "help_note", "")),
        "evidence": to_str(get(ref, "evidence", "")),
        "log_path": log if os.path.isfile(log) else "",
        "log_bytes": os.path.getsize(log) if os.path.isfile(log) else 0,
        "last_words": last_words,
        "repo": repo,
        "base": base,
        "commits": commits,
    }
