"""Tickets: the board, the claim, reports, edits, and attachments (src/tickets.php).

The schema (migrate_tickets, ensure_ticket_columns) is in ticket_runner/db.py.
"""

from __future__ import annotations

import copy
import functools
import math
import os
import re
import secrets
import shutil
from typing import Any

from .. import coerce
from ..config import env_value, now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock_project, sql_int_in, transaction
from ..coerce import get, has_key, is_array, is_empty, lower, to_int, to_str, trim, values
from .evidence import evidence_problems, text_length
from .projects import project_parallel
from .workitems import (
    criterion_covers,
    epic_id_ok,
    item_requirement_ids,
    list_epics,
    requirement_id_ok,
    ticket_dependencies,
    dependency_blockers,
    ticket_spec,
    ticket_status_map,
    work_item_cycle,
    work_item_meta,
)

UPLOAD_ERR_OK = 0
UPLOAD_ERR_INI_SIZE = 1
UPLOAD_ERR_FORM_SIZE = 2
UPLOAD_ERR_NO_FILE = 4


def _cmp(a: Any, b: Any) -> int:
    return (a > b) - (a < b)


def _strcmp(a: str, b: str) -> int:
    """strcmp: byte order."""
    return _cmp(a.encode("utf-8", "surrogateescape"), b.encode("utf-8", "surrogateescape"))


def ticket_fields(summary: str, description: str) -> tuple[str, str]:
    summary = trim(re.sub(r"\s+", " ", summary, flags=re.A))
    description = trim(description)
    if summary == "":
        raise ValueError("A ticket needs a title.")
    if text_length(summary) > 250:
        raise ValueError("The title must be 250 characters or fewer.")
    if text_length(description) > 8000:
        raise ValueError("The details must be 8000 characters or fewer.")
    return summary, description


def load_ticket(db: Connection, key: str) -> dict:
    row = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :key", {"key": key})
    if not row:
        raise ValueError("That ticket does not exist.")
    return row


def require_editable(db: Connection, key: str) -> dict:
    row = load_ticket(db, key)
    if row["status"] == "in_progress":
        raise ValueError("A ticket that is in progress cannot be edited.")
    return row


def list_tickets(db: Connection, project_id: int | None = None) -> list[dict]:
    if project_id is None:
        return fetch_all(db, "SELECT * FROM tickets ORDER BY created_at ASC, id ASC")
    return fetch_all(db, "SELECT * FROM tickets WHERE project_id = :project ORDER BY created_at ASC, id ASC", {"project": project_id})


CLAIM_COLUMNS = ("claim_user_id", "claim_machine", "claim_agent", "claim_run_id", "lease_expires_at")


def claim_next_ticket(db: Connection, project_ids: list[int] | None = None, user_id: int | None = None,
                      claim: dict[str, Any] | None = None) -> dict | None:
    """Claim the next ready to-do ticket.

    None claims any project (bin/run.php). A list claims only those projects. Empty claims none.
    Without user_id (the legacy server runner) a project claims another ticket only while it has fewer in progress
    than its limit. Dependencies still apply.
    While a project's design ticket is open (design.design_gates), it is the only one of that project claimed.

    user_id (the jobs API): tickets assigned to that user come first and tickets assigned to someone else are
    skipped; among tickets sent back by review, the ones this user authored come first. claim sets the claim
    columns (CLAIM_COLUMNS) in the same UPDATE.
    """
    if project_ids is not None and len(project_ids) == 0:
        return None
    # The projects' handout locks are taken before anything is read (lock_project).
    with transaction(db):
        # Two agents never get the same ticket (and the legacy runner's limit holds): the projects' handout
        # locks first, then everything is read (READ COMMITTED reads what the last holder committed).
        if project_ids is None:
            lock_project(db, *[r["project_id"] for r in fetch_all(db, "SELECT DISTINCT project_id FROM tickets WHERE status = 'todo'")])
        else:
            lock_project(db, *project_ids)
        used: dict[int, int] = {}
        for busy in fetch_all(db, "SELECT project_id FROM tickets WHERE status = 'in_progress'"):
            pid = to_int(get(busy, "project_id", 0))
            used[pid] = used.get(pid, 0) + 1
        sql = "SELECT * FROM tickets WHERE status = 'todo'"
        params: dict[str, Any] = {}
        if project_ids is not None:
            holders, params = sql_int_in("project", project_ids)
            sql += " AND project_id IN (" + holders + ")"
        # Review feedback first, then a position set on the board, then oldest, then file order.
        sql += " ORDER BY "
        if user_id is not None:
            # The jobs API: this user's assigned tickets first; someone else's are skipped. Among review
            # feedback, the original author's own tickets first.
            sql = sql.replace(" ORDER BY ", " AND (assignee_id IS NULL OR assignee_id = :uid) ORDER BY ")
            sql += """CASE WHEN assignee_id = :uid THEN 0 ELSE 1 END,
                      CASE WHEN COALESCE(claim_boost, 0) > 0 THEN 0 ELSE 1 END,
                      CASE WHEN COALESCE(claim_boost, 0) > 0 AND author_user_id = :uid THEN 0 ELSE 1 END,
                      """
            params["uid"] = int(user_id)
        sql += """CASE WHEN COALESCE(claim_boost, 0) > 0 THEN 0 ELSE 1 END,
                      COALESCE(claim_boost, 0) ASC,
                      CASE WHEN queue_order IS NULL THEN 1 ELSE 0 END,
                      queue_order ASC,
                      created_at ASC,
                      CASE WHEN sort_order IS NULL THEN 1 ELSE 0 END,
                      sort_order ASC,
                      id ASC"""
        todos = fetch_all(db, sql, params)
        limits: dict[int, int] = {}
        open_rows = []
        for candidate in todos:
            pid = to_int(get(candidate, "project_id", 0))
            # The jobs API (user_id set) has no limit: each agent that asks takes a ticket.
            if user_id is None:
                if pid not in limits:
                    limits[pid] = project_parallel(db, pid)
                if used.get(pid, 0) >= limits[pid]:
                    continue
            open_rows.append(candidate)
        # A project whose design ticket is open hands out only that ticket (services/design.py).
        from .design import design_gates

        gates = design_gates(db, [to_int(get(r, "project_id", 0)) for r in open_rows])
        if gates:
            open_rows = [r for r in open_rows if gates.get(to_int(get(r, "project_id", 0)), r["ticket_key"]) == r["ticket_key"]]
        row = next_ready_ticket(open_rows, ticket_status_map(db))
        if row is None:
            return None
        now = now_iso()
        sets = ""
        update: dict[str, Any] = {"now": now, "id": row["id"]}
        for column, value in (claim or {}).items():
            if column not in CLAIM_COLUMNS:
                raise RuntimeError("Unknown claim column " + column)
            sets += ", " + column + " = :c_" + column
            update["c_" + column] = value
        cur = db.execute(
            "UPDATE tickets SET status = 'in_progress', queue_order = NULL, updated_at = :now" + sets
            + " WHERE id = :id AND status = 'todo'",
            update,
        )
        if cur.rowcount != 1:
            return None
    row["status"] = "in_progress"
    row["updated_at"] = now
    row.update(claim or {})
    return row


def next_ready_ticket(todos: list[dict], status_by_key: dict[str, str]) -> dict | None:
    """The first to-do ticket whose dependencies are all done. Order is the caller's."""
    for row in todos:
        if not dependency_blockers(row, status_by_key):
            return row
    return None


def parse_report_args(argv: list[str]) -> dict:
    key = status = note = test_cmd = cypress_cmd = cypress_skip = cypress_pr = ""
    prs: list[str] = []
    count = len(argv)
    i = 1
    while i < count:
        arg = argv[i]
        value = argv[i + 1] if i + 1 < count else ""
        if arg == "--key":
            key = value
        elif arg == "--status":
            status = value
        elif arg == "--note":
            note = value
        elif arg == "--pr":
            prs.append(value)
        elif arg == "--test-cmd":
            test_cmd = value
        elif arg == "--cypress-cmd":
            cypress_cmd = value
        elif arg == "--cypress-skip":
            cypress_skip = value
        elif arg == "--cypress-pr":
            cypress_pr = value
        else:
            raise ValueError("Unknown argument " + arg)
        i += 2
    if key == "" or status == "":
        raise ValueError(
            "Usage: report --key KEY --status done --pr URL --test-cmd COMMAND [--cypress-cmd COMMAND --cypress-pr URL | "
            "--cypress-skip REASON] | report --key KEY --status need_help --note TEXT"
        )
    return {
        "key": key,
        "status": status,
        "note": note,
        "pr": prs,
        "test_cmd": test_cmd,
        "cypress_cmd": cypress_cmd,
        "cypress_skip": cypress_skip,
        "cypress_pr": cypress_pr,
    }


def report_ticket(db: Connection, key: str, status: str, pr_urls: list, note: str, evidence: str = "",
                  merged: bool = False) -> None:
    if status != "done" and status != "need_help":
        raise ValueError("Status must be done or need_help.")
    urls = [u for u in (trim(to_str(u)) for u in pr_urls) if u != ""]
    note = trim(note)
    evidence = trim(evidence)
    if status == "done" and not urls:
        raise ValueError("done requires a pull request URL.")
    if status == "done":
        problems = evidence_problems(evidence)
        if problems:
            raise ValueError(" ".join(problems))
    if status == "need_help" and note == "":
        raise ValueError("need_help requires a note.")

    current = fetch_one(db, "SELECT status FROM tickets WHERE ticket_key = :key", {"key": key})
    if not current or current["status"] != "in_progress":
        raise ValueError("Only an in-progress ticket can be reported.")

    now = now_iso()
    # The agent reports done when the pull request is open. The ticket then waits in review
    # until that pull request is approved. Auto-approve merges first and stores done.
    # need_help keeps any saved review comments.
    if status == "done":
        row = load_ticket(db, key)
        next_status = "done" if merged else ("human_approval" if ticket_wants_human_approval(db, row) else "in_review")
        cur = db.execute(
            """UPDATE tickets SET status = :status, help_note = '', help_steps = '', help_reply = '', pr_urls = :prs, evidence = :evidence,
                claim_boost = 0, queue_order = NULL, review_epoch = :epoch, quiet_returns = 0, help_attempts = 0, updated_at = :now
             WHERE ticket_key = :key AND status = 'in_progress'""",
            {"status": next_status, "prs": "\n".join(urls), "evidence": evidence, "epoch": now, "now": now, "key": key},
        )
    else:
        from .need_help import notify_need_help, server_help

        steps, reply = server_help("legacy")
        cur = db.execute(
            """UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps, help_reply = :reply,
                pr_urls = '', evidence = '',
                review_epoch = '', queue_order = NULL, blocked_from = 'in_progress', updated_at = :now
             WHERE ticket_key = :key AND status = 'in_progress'""",
            {"note": note, "steps": steps, "reply": reply, "now": now, "key": key},
        )
    if cur.rowcount != 1:
        raise ValueError("Only an in-progress ticket can be reported.")
    if status == "done":
        row = load_ticket(db, key)
        from .email import notify_human_approval, notify_ticket_done

        if next_status == "human_approval":
            notify_human_approval(db, int(row["project_id"]), key, str(row.get("summary") or ""))
        elif next_status == "done":
            notify_ticket_done(db, int(row["project_id"]), key, str(row.get("summary") or ""))
    elif status == "need_help":
        notify_need_help(db, key)


def stop_running_ticket(db: Connection, key: str, reason: str = "Stopped from the board.") -> None:
    # runner.py and watchdog.py are ported separately.
    from .runner import ticket_agent_file
    from .watchdog import pid_matches, stop_process

    row = load_ticket(db, key)
    if row["status"] != "in_progress":
        raise ValueError("Only a ticket that is running can be stopped.")
    pid_path = ticket_agent_file(key, "pid")
    pid = 0
    if os.path.isfile(pid_path):
        with open(pid_path, encoding="utf-8", errors="replace") as fh:
            pid = to_int(trim(fh.read()))
    agent = os.environ.get("AGENT_BIN", "")
    bin_name = os.path.basename(agent if agent != "" else "agent")
    if pid_matches(pid, bin_name):
        stop_process(pid)
    log = ticket_agent_file(key, "log")
    directory = os.path.dirname(log)
    if not os.path.isdir(directory):
        os.makedirs(directory, mode=0o700, exist_ok=True)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("[" + now_iso() + "] " + reason + "\n")
    note = trim(to_str(get(row, "help_note", "")))
    line = reason
    if line not in note:
        note = line if note == "" else note + "\n\n" + line
    # A job's claim (an agent on someone's machine) ends too: its next heartbeat is refused.
    cur = db.execute(
        """UPDATE tickets SET status = 'todo', help_note = :note, queue_order = NULL, updated_at = :now,
            claim_user_id = NULL, claim_machine = '', claim_agent = '', claim_run_id = '', lease_expires_at = ''
         WHERE ticket_key = :key AND status = 'in_progress'""",
        {"note": note, "now": now_iso(), "key": key},
    )
    if cur.rowcount != 1:
        raise ValueError("Only a ticket that is running can be stopped.")
    place_todo_ticket(db, key)


def blocked_for(db: Connection, key: str) -> dict | None:
    """Besides the project's owners, who answers a blocked ticket: the person whose agent ran it last
    ({id, login}), or None when no agent ran it."""
    row = fetch_one(db, """SELECT u.id, u.login FROM job_runs r JOIN users u ON u.id = r.user_id
                           WHERE r.ticket_key = :k ORDER BY r.started_at DESC, r.seq DESC LIMIT 1""", {"k": key})
    return {"id": int(row["id"]), "login": str(row["login"])} if row else None


def requeue_ticket(db: Connection, key: str, answer: str, login: str = "") -> None:
    """Move a blocked ticket back to to do. The details a person adds go on the ticket's notes, under their
    name, after the reason it was blocked: the next agent reads both in its brief, and people see them on the card."""
    row = fetch_one(db, "SELECT help_note FROM tickets WHERE ticket_key = :key AND status = 'need_help'", {"key": key})
    if not row:
        raise ValueError("Only a need_help ticket can go back to todo.")
    answer = trim(answer)
    note = to_str(row["help_note"])
    if answer != "":
        who = "Details from " + login if login != "" else "Details"
        note = (coerce.rtrim(note) + "\n\n" if trim(note) != "" else "") + who + ": " + answer
    cur = db.execute(
        """UPDATE tickets SET status = 'todo', help_note = :note, help_steps = '', help_reply = '',
            help_watch = '', help_ready = '', help_ready_mailed = 0,
            queue_order = NULL, help_attempts = 0, blocked_from = '', updated_at = :now
         WHERE ticket_key = :key AND status = 'need_help'""",
        {"note": note, "now": now_iso(), "key": key},
    )
    if cur.rowcount != 1:
        raise ValueError("Only a need_help ticket can go back to todo.")
    place_todo_ticket(db, key)


def return_quiet_ticket(db: Connection, key: str, note: str) -> None:
    """Put an in-progress ticket back in to-do after the checker stopped a silent agent.
    Counts the return and places the ticket by priority and dependencies."""
    cur = db.execute(
        """UPDATE tickets SET status = 'todo', help_note = :note,
            quiet_returns = COALESCE(quiet_returns, 0) + 1, updated_at = :now
         WHERE ticket_key = :key AND status = 'in_progress'""",
        {"note": trim(note), "now": now_iso(), "key": key},
    )
    if cur.rowcount != 1:
        raise ValueError("Only an in-progress ticket can go back to todo.")
    place_todo_ticket(db, key)


def ticket_columns() -> dict[str, str]:
    return {
        "todo": "To do",
        "in_progress": "In progress",
        "ready_for_review": "Ready for review",
        "in_review": "In review",
        "need_help": "Needs human",
        "done": "Done",
    }


def board_column_key(ticket: dict) -> str:
    """The board column for a ticket. Human approval, a GitHub wait, and need_help share Needs human."""
    from .human_need import human_need_kind

    if human_need_kind(ticket) != "":
        return "need_help"
    status = trim(to_str(ticket.get("status")))
    if status != "in_review":
        return status
    return "in_review" if ticket.get("reviewer_user_id") is not None else "ready_for_review"


_BLOCKED_FROM = frozenset({"in_progress", "in_review"})


def blocked_from_status(status: str) -> str:
    """When a ticket becomes need_help, record whether it was implementing or in review."""
    s = trim(to_str(status))
    return s if s in _BLOCKED_FROM else ""


def blocked_from_label(value: str) -> str:
    return ticket_columns().get(trim(to_str(value)), "")


def ticket_human_approval_flag(ticket: dict) -> bool:
    return to_int(get(ticket, "human_approval", 0)) == 1


def ticket_wants_human_approval(db: Connection, ticket: dict) -> bool:
    """True when the ticket or its epic asks for a person to approve before review."""
    if ticket_human_approval_flag(ticket):
        return True
    epic = trim(to_str(get(ticket, "epic", "")))
    if epic == "":
        return False
    from .workitems import epic_human_approval

    return epic_human_approval(db, to_int(get(ticket, "project_id", 0)), epic)


def approve_human_ticket(db: Connection, key: str) -> None:
    """A person accepted the work: the ticket moves on to agent review and CI."""
    row = load_ticket(db, key)
    if row["status"] != "human_approval":
        raise ValueError("Only a ticket in Human approval can be approved.")
    now = now_iso()
    cur = db.execute(
        """UPDATE tickets SET status = 'in_review', ci_state = 'pending', ci_since = :now, updated_at = :now
         WHERE ticket_key = :key AND status = 'human_approval'""",
        {"now": now, "key": key},
    )
    if cur.rowcount != 1:
        raise ValueError("Only a ticket in Human approval can be approved.")


def ask_human_changes(db: Connection, key: str, text: str, login: str = "") -> None:
    """A person asked for changes: back to to-do with their text. The branch and pull request stay."""
    asked = trim(text)
    if asked == "":
        raise ValueError("Ask for changes needs a text.")
    row = load_ticket(db, key)
    if row["status"] != "human_approval":
        raise ValueError("Only a ticket waiting for approval can be sent back.")
    note = to_str(row.get("help_note") or "")
    who = "Changes asked by " + login if login != "" else "Changes asked"
    note = (coerce.rtrim(note) + "\n\n" if trim(note) != "" else "") + who + ": " + asked
    cur = db.execute(
        """UPDATE tickets SET status = 'todo', help_note = :note, queue_order = NULL, updated_at = :now
         WHERE ticket_key = :key AND status = 'human_approval'""",
        {"note": note, "now": now_iso(), "key": key},
    )
    if cur.rowcount != 1:
        raise ValueError("Only a ticket waiting for approval can be sent back.")
    place_todo_ticket(db, key)


def ticket_prefix_ok(prefix: str) -> bool:
    return re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,9}", prefix) is not None


def _next_key(db: Connection, prefix: str) -> str:
    # One statement: the upsert takes the row lock, so two transactions never get the same number.
    n = fetch_value(db, """INSERT INTO ticket_seq (id, n) VALUES (1, 1)
                           ON CONFLICT (id) DO UPDATE SET n = ticket_seq.n + 1 RETURNING n""")
    return prefix + "-" + str(to_int(n))


def create_todo_ticket(db: Connection, summary: str, description: str, prefix: str = "T", project_id: int = 0) -> dict:
    """Store a to-do ticket and return the row fields. The key is assigned here. No remote call."""
    summary, description = ticket_fields(summary, description)
    if not ticket_prefix_ok(prefix):
        raise ValueError("Ticket prefix must start with a letter and use only letters and digits.")
    now = now_iso()
    with transaction(db):
        key = _next_key(db, prefix)
        db.execute(
            """INSERT INTO tickets (
                ticket_key, summary, description, status, help_note, pr_urls, evidence, created_at, updated_at, project_id
            ) VALUES (
                :ticket_key, :summary, :description, 'todo', '', '', '', :created_at, :updated_at, :project_id
            )""",
            {"ticket_key": key, "summary": summary, "description": description, "created_at": now, "updated_at": now,
             "project_id": project_id},
        )
    return {"ticket_key": key, "summary": summary, "description": description, "status": "todo"}


def update_ticket(db: Connection, key: str, summary: str, description: str) -> None:
    require_editable(db, key)
    summary, description = ticket_fields(summary, description)
    cur = db.execute(
        """UPDATE tickets SET summary = :summary, description = :description, updated_at = :now
         WHERE ticket_key = :key AND status != 'in_progress'""",
        {"summary": summary, "description": description, "now": now_iso(), "key": key},
    )
    if cur.rowcount == 1:
        return
    current = load_ticket(db, key)
    if current["status"] == "in_progress" or current["summary"] != summary or current["description"] != description:
        raise ValueError("A ticket that is in progress cannot be edited.")


def queue_value(ticket: dict) -> int | None:
    if "queue_order" not in ticket or ticket["queue_order"] is None or ticket["queue_order"] == "":
        return None
    return to_int(ticket["queue_order"])


def _sort_missing(ticket: dict) -> bool:
    v = ticket.get("sort_order")
    return v is None or v == ""


def ticket_age_order(left: dict, right: dict) -> int:
    cmp = _strcmp(to_str(get(left, "created_at", "")), to_str(get(right, "created_at", "")))
    if cmp != 0:
        return cmp
    left_missing = _sort_missing(left)
    right_missing = _sort_missing(right)
    if left_missing != right_missing:
        return _cmp(left_missing, right_missing)
    if not left_missing and to_int(left["sort_order"]) != to_int(right["sort_order"]):
        return _cmp(to_int(left["sort_order"]), to_int(right["sort_order"]))
    return _cmp(to_int(get(left, "id", 0)), to_int(get(right, "id", 0)))


def todo_order(left: dict, right: dict) -> int:
    """To-do order is also the claim order: review feedback, then a board position, then oldest, then file order."""
    left_boost = 0 if to_int(get(left, "claim_boost", 0)) > 0 else 1
    right_boost = 0 if to_int(get(right, "claim_boost", 0)) > 0 else 1
    if left_boost != right_boost:
        return _cmp(left_boost, right_boost)
    if left_boost == 0:
        cmp = _cmp(to_int(left["claim_boost"]), to_int(right["claim_boost"]))
        if cmp != 0:
            return cmp
    left_queue = queue_value(left)
    right_queue = queue_value(right)
    if (left_queue is None) != (right_queue is None):
        return 1 if left_queue is None else -1
    if left_queue is not None and left_queue != right_queue:
        return _cmp(left_queue, right_queue)
    return ticket_age_order(left, right)


def order_column(cards: list[dict], status: str) -> list[dict]:
    cards = list(cards)
    if status == "todo":
        return sorted(cards, key=functools.cmp_to_key(todo_order))
    manual = any(queue_value(card) is not None for card in cards)

    def compare(left: dict, right: dict) -> int:
        if manual:
            left_queue = queue_value(left)
            right_queue = queue_value(right)
            if (left_queue is None) != (right_queue is None):
                return 1 if left_queue is None else -1
            if left_queue is not None and left_queue != right_queue:
                return _cmp(left_queue, right_queue)
        cmp = _strcmp(to_str(get(right, "updated_at", "")), to_str(get(left, "updated_at", "")))
        if cmp != 0:
            return cmp
        return _cmp(to_int(get(right, "id", 0)), to_int(get(left, "id", 0)))

    return sorted(cards, key=functools.cmp_to_key(compare))


_PRIORITY_RANK = {"must": 0, "should": 1, "could": 2}


def priority_rank(ticket: dict) -> int:
    """must, then should, then could, then empty or any other stored value."""
    return _PRIORITY_RANK.get(lower(trim(to_str(get(ticket, "priority", "")))), 3)


def _walk_keys(start: str, edges: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(edges.get(start, []))
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        stack.extend(edges.get(key, []))
    return seen


def _dependency_edges(tickets: list[dict]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    depends: dict[str, list[str]] = {}
    dependents: dict[str, list[str]] = {}
    for ticket in tickets:
        key = to_str(ticket["ticket_key"])
        depends[key] = ticket_dependencies(ticket)
        dependents.setdefault(key, [])
    for key, deps in depends.items():
        for dep in deps:
            dependents.setdefault(dep, []).append(key)
    return depends, dependents


def todo_place_index(ticket: dict, others: list[dict], project_tickets: list[dict]) -> int:
    """Where a ticket returning to to-do sits among the other to-do tickets of its project.

    Review feedback and an open design ticket stay ahead of the rest. Inside that window the ticket
    sits after the to-do tickets it depends on and before the to-do tickets that depend on it, then
    by priority (must, should, could, empty).
    """
    key = to_str(ticket["ticket_key"])
    depends, dependents = _dependency_edges(project_tickets)
    ancestors = _walk_keys(key, depends)
    descendants = _walk_keys(key, dependents)

    earliest = 0
    latest = len(others)
    boosted = to_int(get(ticket, "claim_boost", 0)) > 0
    boost_end = 0
    while boost_end < len(others) and to_int(get(others[boost_end], "claim_boost", 0)) > 0:
        boost_end += 1
    if boosted:
        latest = min(latest, boost_end)
    else:
        earliest = max(earliest, boost_end)

    if to_str(get(ticket, "kind", "")) != "design":
        for i, other in enumerate(others):
            if to_str(get(other, "kind", "")) == "design":
                earliest = max(earliest, i + 1)
                break

    window_start, window_end = earliest, latest
    for i, other in enumerate(others):
        other_key = to_str(other["ticket_key"])
        if other_key in ancestors:
            earliest = max(earliest, i + 1)
        if other_key in descendants:
            latest = min(latest, i)

    earliest = min(max(earliest, window_start), window_end)
    latest = max(min(latest, window_end), window_start)
    if earliest > latest:
        earliest = latest

    # An open design ticket stays at the front of to-do, after review feedback.
    if to_str(get(ticket, "kind", "")) == "design":
        return earliest

    rank = priority_rank(ticket)
    for i in range(earliest, latest):
        if priority_rank(others[i]) > rank:
            return i
    return latest


def place_todo_ticket(db: Connection, key: str) -> None:
    """Insert a to-do ticket at the place its priority and dependencies give it, and store that order."""
    row = load_ticket(db, key)
    if to_str(row["status"]) != "todo":
        return
    project_id = to_int(get(row, "project_id", 0))
    with transaction(db):
        lock_project(db, project_id)
        project_tickets = list_tickets(db, project_id)
        todos = [t for t in project_tickets if to_str(t["status"]) == "todo"]
        ordered = order_column(todos, "todo")
        current = next((t for t in ordered if to_str(t["ticket_key"]) == key), row)
        others = [t for t in ordered if to_str(t["ticket_key"]) != key]
        others.insert(todo_place_index(current, others, project_tickets), current)
        for n, ticket in enumerate(others):
            db.execute("UPDATE tickets SET queue_order = :n WHERE ticket_key = :key",
                       {"n": n, "key": ticket["ticket_key"]})


def move_ticket(db: Connection, key: str, direction: str, position: int | None = None) -> None:
    """Move a ticket within its column. In To do this is the order the runner claims, after review feedback."""
    row = load_ticket(db, key)
    if row["status"] == "in_progress":
        raise ValueError("A ticket that is in progress cannot be reordered.")
    if direction not in ("up", "down", "place"):
        raise ValueError("Unknown move.")
    status = to_str(row["status"])
    ordered = order_column([t for t in list_tickets(db) if to_str(t["status"]) == status], status)
    index = None
    for i, ticket in enumerate(ordered):
        if to_str(ticket["ticket_key"]) == key:
            index = i
            break
    if index is None:
        raise ValueError("That ticket does not exist.")
    last = len(ordered) - 1
    if direction == "up":
        to = index - 1
    elif direction == "down":
        to = index + 1
    else:
        if position is None:
            raise ValueError("Enter a position.")
        to = min(last, max(0, position - 1))
    if to < 0 or to > last or to == index:
        return
    if status == "todo":
        from_boost = to_int(get(ordered[index], "claim_boost", 0)) > 0
        to_boost = to_int(get(ordered[to], "claim_boost", 0)) > 0
        if from_boost != to_boost:
            raise ValueError("Review feedback stays ahead of the other to-do tickets.")
    moved = ordered.pop(index)
    ordered.insert(to, moved)
    with transaction(db):
        lock_project(db, to_int(get(moved, "project_id", 0)))
        for n, ticket in enumerate(ordered):
            db.execute("UPDATE tickets SET queue_order = :n WHERE ticket_key = :key", {"n": n, "key": ticket["ticket_key"]})


def delete_ticket(db: Connection, key: str, directory: str) -> list[str]:
    """Delete a ticket that is not in progress, its files, and any dependency on it.
    Returns the tickets that no longer depend on it."""
    row = load_ticket(db, key)
    if row["status"] == "in_progress":
        raise ValueError("A ticket that is in progress cannot be deleted.")
    with transaction(db):
        files = list_ticket_attachments(db, key)
        affected = detach_ticket(db, key, to_int(get(row, "project_id", 0)))
        db.execute("DELETE FROM attachments WHERE ticket_key = :key", {"key": key})
        cur = db.execute("DELETE FROM tickets WHERE ticket_key = :key AND status != 'in_progress'", {"key": key})
        if cur.rowcount != 1:
            raise ValueError("A ticket that is in progress cannot be deleted.")
    for file in files:
        stored = to_str(file["stored_name"])
        if re.fullmatch(r"[a-f0-9]{32}", stored):
            path = directory + "/" + stored
            if os.path.isfile(path):
                os.unlink(path)
    return affected


def tickets_by_key(db: Connection, project_id: int | None = None) -> dict[str, dict]:
    return {to_str(row["ticket_key"]): row for row in list_tickets(db, project_id)}


def detach_ticket(db: Connection, key: str, project_id: int | None = None) -> list[str]:
    affected = []
    now = now_iso()
    for id, row in tickets_by_key(db, project_id).items():
        if id == key:
            continue
        deps = ticket_dependencies(row)
        spec = ticket_spec(row)
        new_deps = [d for d in deps if d != key]
        spec_changed = False
        if spec is not None:
            if coerce.isset(spec, "depends_on") and is_array(spec["depends_on"]):
                old = values(spec["depends_on"])
                filtered = [d for d in old if to_str(d) != key]
                if filtered != old:
                    spec["depends_on"] = filtered
                    spec_changed = True
            context = copy.deepcopy(coerce.as_map(spec["context"])) if is_array(get(spec, "context")) else {}
            for field in ("builds_on", "needed_by"):
                if not is_array(get(context, field)):
                    continue
                entries = values(context[field])
                filtered = [e for e in entries if not is_array(e) or to_str(get(e, "id", "")) != key]
                if len(filtered) != len(entries):
                    context[field] = filtered
                    spec_changed = True
            if spec_changed:
                if is_empty(context):
                    spec.pop("context", None)
                else:
                    spec["context"] = context
                store_spec(db, id, spec)
        if new_deps != deps:
            db.execute("UPDATE tickets SET depends_on = :deps, updated_at = :now WHERE ticket_key = :key",
                       {"deps": ",".join(new_deps), "now": now, "key": id})
            affected.append(id)
    return affected


def store_spec(db: Connection, key: str, spec: dict) -> None:
    db.execute("UPDATE tickets SET spec = :spec WHERE ticket_key = :key",
               {"spec": coerce.json_encode(spec, unescaped_slashes=True, unescaped_unicode=True), "key": key})


# What a ticket's hands-on review test can need beyond a terminal. Each trun says which of these its agent can
# do (`trun can`); a review is offered only to an agent that can do everything its ticket needs.
TEST_NEEDS: dict[str, str] = {
    "browser": "Drive a web browser: open pages, click, type, take screenshots",
    "desktop": "Open and click through a desktop app (screen control)",
    "mobile": "Run the app in an iOS or Android simulator or emulator",
}


def clean_test_needs(value: Any) -> list[str]:
    """A list (or comma-separated text) of TEST_NEEDS names, in TEST_NEEDS order. Unknown names are refused."""
    if isinstance(value, str):
        items = re.split(r"[\s,]+", value)
    elif is_array(value):
        items = [to_str(v) for v in values(value)]
    else:
        items = []
    wanted = {trim(lower(i)) for i in items if trim(to_str(i)) != ""}
    unknown = sorted(wanted - set(TEST_NEEDS))
    if unknown:
        raise ValueError("Testing needs must be " + ", ".join(TEST_NEEDS) + " (not " + ", ".join(unknown) + ").")
    return [name for name in TEST_NEEDS if name in wanted]


def ticket_test_needs(ticket: dict) -> list[str]:
    """The stored needs of a ticket row; a name this server no longer knows is dropped."""
    return [n for n in to_str(get(ticket, "test_needs", "")).split(",") if n in TEST_NEEDS]


def ticket_input_from_post(post: dict) -> dict:
    """The shape the edit form posts and redisplays."""
    deps = get(post, "depends_on", [])
    if isinstance(deps, str):
        deps = re.split(r"\s*,\s*", deps, flags=re.A)
    if not is_array(deps):
        deps = []
    return {
        "summary": to_str(get(post, "summary", "")),
        "description": to_str(get(post, "description", "")),
        "epic": to_str(get(post, "epic", "")),
        "phase": to_str(get(post, "phase", "")),
        "priority": to_str(get(post, "priority", "")),
        "estimate": to_str(get(post, "estimate", "")),
        "max_minutes": to_str(get(post, "max_minutes", "")),
        "bug_of": to_str(get(post, "bug_of", "")),
        "depends_on": [trim(to_str(d)) for d in values(deps)],
        "goal": to_str(get(post, "goal", "")),
        "short_name": to_str(get(post, "short_name", "")),
        "why": to_str(get(post, "why", "")),
        "provides": to_str(get(post, "provides", "")),
        "terms": to_str(get(post, "terms", "")),
        "scope_in": to_str(get(post, "scope_in", "")),
        "scope_out": to_str(get(post, "scope_out", "")),
        "deliverables": to_str(get(post, "deliverables", "")),
        "tools": to_str(get(post, "tools", "")),
        "entities": to_str(get(post, "entities", "")),
        "decisions": to_str(get(post, "decisions", "")),
        "looks": to_str(get(post, "looks", "")),
        "checks": to_str(get(post, "checks", "")),
        "dod": to_str(get(post, "dod", "")),
        "requirements": to_str(get(post, "requirements", "")),
        "criteria": posted_rows(post, {"ac_id": "id", "ac_criterion": "criterion", "ac_verification": "verification",
                                       "ac_threshold": "threshold", "ac_covers": "covers"}),
        "metrics": posted_rows(post, {"metric_name": "name", "metric_target": "target", "metric_how": "how"}),
        # Only when posted: a form without them (a draft, an old client) keeps the ticket's values.
        **({"test_needs": get(post, "test_needs")} if "test_needs" in post else {}),
        **({"test_instructions": to_str(get(post, "test_instructions", ""))} if "test_instructions" in post else {}),
        **({"human_approval": get(post, "human_approval")} if "human_approval" in post else {}),
    }


def posted_rows(post: dict, fields: dict[str, str]) -> list[dict[str, str]]:
    """fields: posted name => row key."""
    columns: dict[str, list] = {}
    count = 0
    for name, key in fields.items():
        vals = get(post, name, [])
        if not is_array(vals):
            vals = [vals]
        columns[key] = values(vals)
        count = max(count, len(columns[key]))
    rows = []
    for i in range(count):
        rows.append({key: trim(to_str(vals[i] if i < len(vals) and vals[i] is not None else "")) for key, vals in columns.items()})
    return rows


def ticket_input_from_row(ticket: dict) -> dict:
    spec = ticket_spec(ticket) or {}
    context = spec["context"] if is_array(get(spec, "context")) else {}
    scope = spec["scope"] if is_array(get(spec, "scope")) else {}
    criteria = []
    for ac in values(get(spec, "acceptance_criteria", [])):
        if not is_array(ac):
            continue
        criteria.append({
            "id": to_str(get(ac, "id", "")),
            "criterion": to_str(get(ac, "criterion", "")),
            "verification": to_str(get(ac, "verification", "")),
            "threshold": to_str(get(ac, "threshold", "")),
            "covers": ", ".join(criterion_covers(ac)),
        })
    metrics = []
    for metric in values(get(spec, "metrics", [])):
        if not is_array(metric):
            continue
        metrics.append({
            "name": to_str(get(metric, "name", "")),
            "target": to_str(get(metric, "target", "")),
            "how": to_str(get(metric, "how_measured", "")),
        })
    phase = get(ticket, "phase")
    return {
        "summary": to_str(get(ticket, "summary", "")),
        "description": to_str(get(ticket, "description", "")),
        "epic": to_str(get(ticket, "epic", "")),
        "phase": "" if phase is None or phase == "" else str(to_int(phase)),
        "priority": to_str(get(ticket, "priority", "")),
        "estimate": estimate_input(get(ticket, "estimate_days")),
        "max_minutes": str(to_int(ticket["max_minutes"])) if to_int(get(ticket, "max_minutes", 0)) > 0 else "",
        "bug_of": to_str(get(ticket, "bug_of", "")),
        "depends_on": ticket_dependencies(ticket),
        "test_needs": ticket_test_needs(ticket),
        "test_instructions": to_str(get(ticket, "test_instructions", "")),
        "goal": to_str(get(spec, "goal", "")),
        "short_name": to_str(get(context, "short_name", "")),
        "why": to_str(get(context, "why", "")),
        "provides": to_str(get(context, "provides", "")),
        "terms": lines_text(get(context, "terms", [])),
        "scope_in": lines_text(get(scope, "in", [])),
        "scope_out": lines_text(get(scope, "out", [])),
        "deliverables": lines_text(get(spec, "deliverables", [])),
        "tools": lines_text(get(spec, "registers_tools", [])),
        "entities": lines_text(get(spec, "persists_entities", [])),
        "decisions": lines_text(get(spec, "decisions", [])),
        "looks": lines_text(get(spec, "done_looks_like", [])),
        "checks": lines_text(get(spec, "human_checks", [])),
        "dod": lines_text(get(spec, "definition_of_done", [])),
        "requirements": "\n".join(item_requirement_ids(spec)),
        "criteria": criteria,
        "metrics": metrics,
        "human_approval": ticket_human_approval_flag(ticket),
    }


def estimate_input(value: Any) -> str:
    if value is None or value == "":
        return ""
    return coerce.number_format(coerce.to_float(value), 2).rstrip("0").rstrip(".")


def lines_text(value: Any) -> str:
    if not is_array(value):
        return ""
    return "\n".join(line for line in values(value) if isinstance(line, str) and trim(line) != "")


def ticket_form_has_details(input: dict) -> bool:
    """True when the long work-item fields have anything to show."""
    for field in ("terms", "scope_in", "scope_out", "deliverables", "tools", "entities", "decisions", "looks", "checks", "dod", "requirements"):
        if trim(to_str(get(input, field, ""))) != "":
            return True
    for name in ("criteria", "metrics"):
        for row in values(get(input, name, [])):
            if not is_array(row):
                continue
            for value in values(row):
                if trim(to_str(value)) != "":
                    return True
    return False


def save_ticket_edit(db: Connection, key: str, input: dict) -> None:
    row = require_editable(db, key)
    parsed = parse_ticket_form(db, row, input)
    with transaction(db):
        apply_ticket_edit(db, key, row, parsed)


def create_ticket_from_form(db: Connection, input: dict, prefix: str, project_id: int) -> str:
    """Create a ticket from the full form: title, details, requirements, acceptance criteria and the rest.
    Everything is checked first, and the ticket appears on the board only once all of it is saved."""
    if not ticket_prefix_ok(prefix):
        raise ValueError("Ticket prefix must start with a letter and use only letters and digits.")
    parsed = parse_ticket_form(db, new_ticket_row(project_id), input)
    with transaction(db):
        key = insert_parsed_ticket(db, parsed, prefix, project_id)
    return key


def new_ticket_row(project_id: int) -> dict:
    """The row a new ticket's form is checked against."""
    return {"ticket_key": "", "project_id": project_id, "epic": "", "priority": "", "depends_on": "", "summary": "",
            "human_approval": 0}


def insert_parsed_ticket(db: Connection, parsed: dict, prefix: str, project_id: int) -> str:
    """Number and insert a to-do ticket, then write the parsed form onto it. The caller holds the transaction."""
    if not ticket_prefix_ok(prefix):
        raise ValueError("Ticket prefix must start with a letter and use only letters and digits.")
    now = now_iso()
    key = _next_key(db, prefix)
    db.execute(
        """INSERT INTO tickets (ticket_key, summary, description, status, help_note, pr_urls, evidence, created_at, updated_at, project_id)
         VALUES (:key, :summary, :description, 'todo', '', '', '', :now, :now, :project)""",
        {"key": key, "summary": parsed["summary"], "description": parsed["description"], "now": now, "project": project_id},
    )
    apply_ticket_edit(db, key, load_ticket(db, key), parsed)
    return key


def apply_ticket_edit(db: Connection, key: str, row: dict, parsed: dict) -> None:
    """Write a parsed form onto a ticket. The caller holds the transaction."""
    old_deps = ticket_dependencies(row)
    old_summary = to_str(row["summary"])
    db.execute(
        """UPDATE tickets SET summary = :summary, description = :description, epic = :epic, phase = :phase,
            priority = :priority, estimate_days = :estimate, max_minutes = :max_minutes, bug_of = :bug_of, depends_on = :depends,
            test_needs = :test_needs, test_instructions = :test_instructions, human_approval = :human_approval, updated_at = :now
         WHERE ticket_key = :key AND status != 'in_progress'""",
        {
            "summary": parsed["summary"],
            "description": parsed["description"],
            "epic": parsed["epic"],
            "phase": parsed["phase"],
            "priority": parsed["priority"],
            "estimate": parsed["estimate"],
            "max_minutes": parsed.get("max_minutes"),
            "bug_of": to_str(parsed.get("bug_of", "")),
            "depends": ",".join(parsed["depends_on"]),
            "test_needs": ",".join(parsed.get("test_needs") or []),
            "test_instructions": to_str(parsed.get("test_instructions", "")),
            "human_approval": 1 if parsed.get("human_approval") else 0,
            "now": now_iso(),
            "key": key,
        },
    )
    saved = load_ticket(db, key)
    if saved["status"] == "in_progress":
        raise ValueError("A ticket that is in progress cannot be edited.")
    original = ticket_spec(row)
    if original is not None or ticket_body_present(parsed):
        spec = compose_ticket_spec(key, original, parsed, tickets_by_key(db, to_int(get(row, "project_id", 0))))
        if original is None or not spec_equal(original, spec):
            store_spec(db, key, spec)
    patch_needed_by(db, key, old_deps, parsed["depends_on"], parsed["summary"])
    if old_summary != parsed["summary"]:
        refresh_link_titles(db, key, parsed["summary"])


def parse_ticket_form(db: Connection, row: dict, input: dict) -> dict:
    summary, description = ticket_fields(to_str(get(input, "summary", "")), to_str(get(input, "description", "")))
    project_id = to_int(get(row, "project_id", 0))
    epic = clean_epic(db, to_str(get(input, "epic", "")), to_str(get(row, "epic", "")), project_id)
    phase = clean_phase(to_str(get(input, "phase", "")))
    priority = clean_priority(to_str(get(input, "priority", "")), to_str(get(row, "priority", "")))
    estimate = clean_estimate(to_str(get(input, "estimate", "")))
    # A form without the field (such as a draft) keeps the ticket's current bug reference.
    if "bug_of" in input:
        bug_of = clean_bug_of(db, to_str(input["bug_of"]), to_str(get(row, "ticket_key", "")), project_id)
    else:
        bug_of = to_str(get(row, "bug_of", ""))
    # A form without the field (such as a draft) keeps the ticket's current limit.
    if "max_minutes" in input:
        max_minutes = clean_max_minutes(to_str(input["max_minutes"]))
    else:
        max_minutes = to_int(row["max_minutes"]) if coerce.isset(row, "max_minutes") and to_int(row["max_minutes"]) > 0 else None
    depends = clean_dependencies(db, to_str(row["ticket_key"]), get(input, "depends_on", []), ticket_dependencies(row), project_id)
    # Optional: what the reviewer's hands-on test needs, and how to do it. Missing from the form: kept.
    test_needs = clean_test_needs(input["test_needs"]) if "test_needs" in input else ticket_test_needs(row)
    if "test_instructions" in input:
        test_instructions = bounded_text(trim(to_str(input["test_instructions"])), 4000, "How to test it")
    else:
        test_instructions = to_str(get(row, "test_instructions", ""))
    if "human_approval" in input:
        flag = input.get("human_approval")
        human_approval = flag is True or flag in (1, "1", "true", "yes", "on")
    else:
        human_approval = ticket_human_approval_flag(row)
    original = ticket_spec(row) or {}
    requirements = clean_requirement_ids(db, to_str(get(input, "requirements", "")), item_requirement_ids(original), project_id)
    criteria = clean_criteria(get(input, "criteria", []), requirements)
    metrics = clean_metrics(get(input, "metrics", []))
    return {
        "summary": summary,
        "description": description,
        "epic": epic,
        "phase": phase,
        "priority": priority,
        "estimate": estimate,
        "max_minutes": max_minutes,
        "bug_of": bug_of,
        "depends_on": depends,
        "test_needs": test_needs,
        "test_instructions": test_instructions,
        "goal": bounded_text(to_str(get(input, "goal", "")), 8000, "The goal"),
        "short_name": bounded_text(to_str(get(input, "short_name", "")), 120, "The short name"),
        "why": bounded_text(to_str(get(input, "why", "")), 8000, "Why it exists"),
        "provides": bounded_text(to_str(get(input, "provides", "")), 8000, "What it provides"),
        "terms": split_lines(to_str(get(input, "terms", "")), 60, 4000, "Terms"),
        "scope_in": split_lines(to_str(get(input, "scope_in", "")), 60, 4000, "In scope"),
        "scope_out": split_lines(to_str(get(input, "scope_out", "")), 60, 4000, "Out of scope"),
        "deliverables": split_lines(to_str(get(input, "deliverables", "")), 60, 4000, "Deliverables"),
        "tools": split_lines(to_str(get(input, "tools", "")), 60, 4000, "Tools"),
        "entities": split_lines(to_str(get(input, "entities", "")), 60, 4000, "Entities"),
        "decisions": split_lines(to_str(get(input, "decisions", "")), 60, 4000, "Decisions"),
        "looks": split_lines(to_str(get(input, "looks", "")), 60, 4000, "What done looks like"),
        "checks": split_lines(to_str(get(input, "checks", "")), 60, 4000, "Human checks"),
        "dod": split_lines(to_str(get(input, "dod", "")), 60, 4000, "Definition of done"),
        "requirements": requirements,
        "criteria": criteria,
        "metrics": metrics,
        "human_approval": human_approval,
    }


def _split_ids(text: str) -> list[str]:
    """preg_split('/[\\s,]+/', $text)."""
    return re.split(r"[\s,]+", text, flags=re.A)


def clean_requirement_ids(db: Connection, text: str, current: list[str], project_id: int) -> list[str]:
    """Requirement ids, one per line or separated by commas. When the project has a requirement catalogue,
    a new id must be in it; ids already on the ticket stay."""
    ids: list[str] = []
    for id in _split_ids(trim(text)):
        id = coerce.upper(trim(id))
        if id == "" or id in ids:
            continue
        if not requirement_id_ok(id):
            raise ValueError("Requirement " + id + " needs an id like FR-REG-04.")
        ids.append(id)
    if len(ids) > 60:
        raise ValueError("A ticket can list 60 requirements.")
    catalogue = coerce.json_decode(work_item_meta(db, project_id).get("requirements", "{}"))
    if is_array(catalogue) and not is_empty(catalogue):
        for id in ids:
            if not coerce.isset(catalogue, id) and id not in current:
                raise ValueError(id + " is not in this project's requirements.")
    return ids


def clean_epic(db: Connection, epic: str, current: str, project_id: int = 0) -> str:
    epic = trim(epic)
    if epic == "":
        return ""
    if not epic_id_ok(epic):
        raise ValueError("Epic id must start with a letter and use only letters, digits, _ or -.")
    epics = list_epics(db, project_id)
    if epic != "" and epic not in epics and epic != current:
        raise ValueError("Unknown epic " + epic + ".")
    return epic


def clean_phase(phase: str) -> int | None:
    phase = trim(phase)
    if phase == "":
        return None
    if re.fullmatch(r"[0-9]{1,2}", phase) is None:
        raise ValueError("Phase must be a whole number from 0 to 99.")
    return int(phase)


def clean_priority(priority: str, current: str) -> str:
    priority = coerce.lower(trim(priority))
    if priority == "":
        return ""
    if priority not in ("must", "should", "could") and priority != coerce.lower(current):
        raise ValueError("Priority must be must, should, or could.")
    return priority


def clean_estimate(estimate: str) -> float | None:
    estimate = trim(estimate)
    if estimate == "":
        return None
    if re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,2})?", estimate) is None:
        raise ValueError("Estimate must be a number from 0 to 999, with at most two decimals.")
    return float(estimate)


def clean_bug_of(db: Connection, value: str, self_key: str, project_id: int) -> str:
    """Blank, or the key of another ticket in the same project that this ticket is a bug in."""
    value = trim(value)
    if value == "":
        return ""
    if value == self_key:
        raise ValueError("A ticket cannot be a bug in itself.")
    found = fetch_one(db, "SELECT project_id FROM tickets WHERE ticket_key = :key", {"key": value})
    if found is None or to_int(found["project_id"]) != project_id:
        raise ValueError("Bug in: " + value + " is not a ticket in this project.")
    return value


def clean_max_minutes(value: str) -> int | None:
    """Blank means the default limit. Otherwise whole minutes from 1 to 1440."""
    value = trim(value)
    if value == "":
        return None
    if re.fullmatch(r"[0-9]{1,4}", value) is None or int(value) < 1 or int(value) > 1440:
        raise ValueError("Time limit must be whole minutes from 1 to 1440, or blank for the default.")
    return int(value)


def ticket_max_minutes(ticket: dict) -> int:
    """The run limit for a ticket: its own max_minutes when set, otherwise WATCHDOG_MAX_MINUTES (45)."""
    own = to_int(get(ticket, "max_minutes", 0))
    if own > 0:
        return own
    default = to_int(env_value("WATCHDOG_MAX_MINUTES", "45"))
    return default if default > 0 else 45


def clean_dependencies(db: Connection, key: str, submitted: Any, previous: list[str], project_id: int = 0) -> list[str]:
    if not is_array(submitted):
        submitted = []
    clean: list[str] = []
    for dep in values(submitted):
        dep = trim(to_str(dep))
        if dep == "" or dep in clean:
            continue
        clean.append(dep)
    if len(clean) > 40:
        raise ValueError("A ticket can depend on 40 tickets.")
    known = tickets_by_key(db, project_id)
    for dep in clean:
        if dep == key:
            raise ValueError("A ticket cannot depend on itself.")
        if dep not in known:
            raise ValueError(dep + " is not a ticket.")
    ordered: list[str] = []
    left = dict.fromkeys(clean, True)
    for dep in previous:
        if dep in left:
            ordered.append(dep)
            del left[dep]
    for dep in clean:
        if dep in left:
            ordered.append(dep)
            del left[dep]
    items = [{"id": id, "depends_on": ordered if id == key else ticket_dependencies(ticket)} for id, ticket in known.items()]
    cycle = work_item_cycle(items)
    if cycle is not None:
        raise ValueError("Dependency cycle: " + " -> ".join(cycle) + ".")
    return ordered


def clean_criteria(rows: Any, requirements: list[str] | None = None) -> list[dict]:
    requirements = requirements or []
    if not is_array(rows):
        return []
    criteria = []
    seen: dict[str, bool] = {}
    for row in values(rows):
        if not is_array(row):
            continue
        id = trim(to_str(get(row, "id", "")))
        criterion = trim(to_str(get(row, "criterion", "")))
        verification = trim(to_str(get(row, "verification", "")))
        threshold = trim(to_str(get(row, "threshold", "")))
        covers_text = trim(to_str(get(row, "covers", "")))
        if id == "" and criterion == "" and verification == "" and threshold == "" and covers_text == "":
            continue
        if re.fullmatch(r"AC-[0-9]+", id) is None:
            raise ValueError("An acceptance criterion needs an id like AC-1.")
        if id in seen:
            raise ValueError(id + " is listed twice.")
        seen[id] = True
        for label, value in (("criterion", criterion), ("verification", verification), ("threshold", threshold)):
            if value == "":
                raise ValueError(id + " needs a " + label + ".")
            if text_length(value) > 8000:
                raise ValueError(id + " " + label + " must be 8000 characters or fewer.")
        covers: list[str] = []
        for rid in _split_ids(covers_text):
            rid = coerce.upper(trim(rid))
            if rid == "" or rid in covers:
                continue
            if rid not in requirements:
                raise ValueError(id + " proves " + rid + ", which is not in this ticket's requirements. Add it there first.")
            covers.append(rid)
        ac: dict[str, Any] = {"id": id, "criterion": criterion, "verification": verification, "threshold": threshold}
        if covers:
            ac["covers"] = covers
        criteria.append(ac)
    if len(criteria) > 40:
        raise ValueError("A ticket can have 40 acceptance criteria.")
    return criteria


def clean_metrics(rows: Any) -> list[dict[str, str]]:
    if not is_array(rows):
        return []
    metrics = []
    for row in values(rows):
        if not is_array(row):
            continue
        name = trim(to_str(get(row, "name", "")))
        target = trim(to_str(get(row, "target", "")))
        how = trim(to_str(get(row, "how", "")))
        if name == "" and target == "" and how == "":
            continue
        if name == "" or target == "":
            raise ValueError("A metric needs a name and a target.")
        if text_length(name) > 200 or text_length(target) > 8000 or text_length(how) > 8000:
            raise ValueError("A metric must be 8000 characters or fewer.")
        metrics.append({"name": name, "target": target, "how": how})
    if len(metrics) > 20:
        raise ValueError("A ticket can have 20 metrics.")
    return metrics


def bounded_text(value: str, max_len: int, label: str) -> str:
    value = trim(value)
    if text_length(value) > max_len:
        raise ValueError(label + " must be " + str(max_len) + " characters or fewer.")
    return value


def split_lines(text: str, max_lines: int, max_each: int, label: str) -> list[str]:
    parts = re.split(r"\r\n|[\n\x0b\x0c\r\x85  ]", text)
    lines = []
    for line in parts:
        line = trim(line)
        if line == "":
            continue
        if text_length(line) > max_each:
            raise ValueError(label + " lines must be " + str(max_each) + " characters or fewer.")
        lines.append(line)
    if len(lines) > max_lines:
        raise ValueError(label + " can have " + str(max_lines) + " lines.")
    return lines


def ticket_body_present(parsed: dict) -> bool:
    for field in ("goal", "short_name", "why", "provides"):
        if parsed[field] != "":
            return True
    for field in ("terms", "scope_in", "scope_out", "deliverables", "tools", "entities", "decisions", "looks", "checks", "dod",
                  "requirements", "criteria", "metrics"):
        if parsed.get(field, []):
            return True
    return False


def compose_ticket_spec(key: str, original: dict | None, parsed: dict, known: dict[str, dict]) -> dict:
    orig = original if original is not None else {}
    spec: dict[str, Any] = copy.deepcopy(orig)
    spec["id"] = to_str(get(spec, "id", key))
    spec["title"] = parsed["summary"]
    spec["description"] = parsed["description"]
    assign_scalar(spec, "epic", parsed["epic"], orig)
    if parsed["phase"] is None:
        spec.pop("phase", None)
    else:
        spec["phase"] = parsed["phase"]
    assign_scalar(spec, "priority", parsed["priority"], orig)
    if parsed["estimate"] is None:
        spec.pop("estimate_days", None)
    else:
        estimate = parsed["estimate"]
        spec["estimate_days"] = int(estimate) if math.floor(estimate) == estimate else estimate
    if parsed["depends_on"] or has_key(orig, "depends_on"):
        spec["depends_on"] = list(parsed["depends_on"])
    else:
        spec.pop("depends_on", None)
    assign_scalar(spec, "goal", parsed["goal"], orig)

    context = coerce.as_map(spec["context"]) if is_array(get(spec, "context")) else {}
    original_context = coerce.as_map(orig["context"]) if is_array(get(orig, "context")) else {}
    assign_scalar(context, "short_name", parsed["short_name"], original_context)
    assign_scalar(context, "why", parsed["why"], original_context)
    assign_scalar(context, "provides", parsed["provides"], original_context)
    assign_list(context, "terms", parsed["terms"], original_context)
    previous = original_context["builds_on"] if is_array(get(original_context, "builds_on")) else []
    context["builds_on"] = builds_on_list(parsed["depends_on"], values(previous), known)
    if not context["builds_on"] and not has_key(original_context, "builds_on"):
        del context["builds_on"]
    if is_empty(context) and not has_key(orig, "context"):
        spec.pop("context", None)
    else:
        spec["context"] = context

    original_scope = orig["scope"] if is_array(get(orig, "scope")) else {}
    scope: dict[str, Any] = {}
    if parsed["scope_in"] or has_key(original_scope, "in"):
        scope["in"] = parsed["scope_in"]
    if parsed["scope_out"] or has_key(original_scope, "out"):
        scope["out"] = parsed["scope_out"]
    if not scope and not has_key(orig, "scope"):
        spec.pop("scope", None)
    else:
        spec["scope"] = scope
    assign_list(spec, "deliverables", parsed["deliverables"], orig)
    assign_list(spec, "registers_tools", parsed["tools"], orig)
    assign_list(spec, "persists_entities", parsed["entities"], orig)
    assign_list(spec, "requirements", parsed.get("requirements", []), orig)
    assign_list(spec, "decisions", parsed["decisions"], orig)
    assign_list(spec, "done_looks_like", parsed["looks"], orig)
    assign_list(spec, "human_checks", parsed["checks"], orig)
    assign_list(spec, "definition_of_done", parsed["dod"], orig)
    if parsed["criteria"] or has_key(orig, "acceptance_criteria"):
        spec["acceptance_criteria"] = copy.deepcopy(parsed["criteria"])
    else:
        spec.pop("acceptance_criteria", None)
    if parsed["metrics"] or has_key(orig, "metrics"):
        metrics = []
        for metric in parsed["metrics"]:
            stored = {"name": metric["name"], "target": metric["target"]}
            if metric["how"] != "":
                stored["how_measured"] = metric["how"]
            metrics.append(stored)
        spec["metrics"] = metrics
    else:
        spec.pop("metrics", None)
    return spec


def assign_scalar(target: dict, key: str, value: str, original: Any) -> None:
    if value == "" and not has_key(original, key):
        target.pop(key, None)
        return
    target[key] = value


def assign_list(target: dict, key: str, vals: list, original: Any) -> None:
    if not vals and not has_key(original, key):
        target.pop(key, None)
        return
    target[key] = list(vals)


def builds_on_list(deps: list[str], previous: list, known: dict[str, dict]) -> list[dict]:
    """Keep the note already stored for a dependency. A new dependency uses that ticket's Provides text."""
    prior: dict[str, Any] = {}
    for entry in previous:
        if is_array(entry) and coerce.isset(entry, "id"):
            prior[to_str(entry["id"])] = entry
    out = []
    for dep in deps:
        if dep in prior:
            entry = copy.deepcopy(coerce.as_map(prior[dep]))
            entry["id"] = dep
            if dep in known:
                entry["title"] = to_str(known[dep]["summary"])
            out.append(entry)
            continue
        other = known.get(dep)
        out.append({
            "id": dep,
            "title": to_str(other["summary"]) if other is not None else dep,
            "provides": provides_text(other) if other is not None else "",
        })
    return out


def provides_text(row: dict) -> str:
    spec = ticket_spec(row)
    context = spec["context"] if is_array(get(spec, "context")) else {}
    return trim(to_str(get(context, "provides", "")))


def patch_needed_by(db: Connection, key: str, old_deps: list[str], new_deps: list[str], summary: str) -> None:
    removed = [d for d in old_deps if d not in new_deps]
    added = [d for d in new_deps if d not in old_deps]
    for dep in removed:
        change_needed_by(db, to_str(dep), key, None)
    for dep in added:
        change_needed_by(db, to_str(dep), key, summary)


def change_needed_by(db: Connection, dep: str, key: str, summary: str | None) -> None:
    row = load_ticket(db, dep)
    spec = ticket_spec(row)
    if spec is None:
        return
    context = coerce.as_map(spec["context"]) if is_array(get(spec, "context")) else {}
    needed = []
    current = get(context, "needed_by")
    for entry in (values(current) if is_array(current) else []):
        if is_array(entry) and to_str(get(entry, "id", "")) != key:
            needed.append(entry)
    if summary is not None:
        needed.append({"id": key, "title": summary})
    if not has_key(context, "needed_by") and not needed:
        return
    context["needed_by"] = needed
    spec["context"] = context
    store_spec(db, dep, spec)


def refresh_link_titles(db: Connection, key: str, summary: str) -> None:
    for id, row in tickets_by_key(db).items():
        if id == key:
            continue
        spec = ticket_spec(row)
        if spec is None or not is_array(get(spec, "context")):
            continue
        context = coerce.as_map(spec["context"])
        changed = False
        for field in ("builds_on", "needed_by"):
            entries = get(context, field)
            if not is_array(entries):
                continue
            for i, entry in coerce.items(entries):
                if is_array(entry) and to_str(get(entry, "id", "")) == key and to_str(get(entry, "title", "")) != summary:
                    entry = coerce.as_map(entry)
                    entry["title"] = summary
                    entries[i] = entry
                    changed = True
        if changed:
            spec["context"] = context
            store_spec(db, id, spec)


def spec_equal(left: dict, right: dict) -> bool:
    return coerce.json_encode(spec_canon(left)) == coerce.json_encode(spec_canon(right))


def spec_canon(value: Any) -> Any:
    if not is_array(value):
        return value
    if coerce.is_list(value):
        return [spec_canon(v) for v in values(value)]
    return {k: spec_canon(value[k]) for k in sorted(value.keys(), key=_ksort_key)}


def _ksort_key(key: Any) -> tuple:
    """ksort order for string keys: integer-like keys first by value, then the rest by byte order."""
    text = to_str(key)
    if re.fullmatch(r"-?[1-9][0-9]*|0", text):
        return (0, int(text), "")
    return (1, 0, text)


def clean_filename(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/").rstrip("/")) if name.replace("\\", "/").rstrip("/") else ""
    name = re.sub(r"[\x00-\x1F\x7F/\\]+", "", name)
    name = trim(name)
    if name == "" or name == "." or name == "..":
        raise ValueError("The file needs a name.")
    if text_length(name) > 120:
        raise ValueError("The file name must be 120 characters or fewer.")
    return name


def attachment_mime(path: str) -> str:
    """finfo MIME type. Uses `file --mime-type`, then the file name, then application/octet-stream."""
    import mimetypes
    import subprocess

    try:
        done = subprocess.run(["file", "--brief", "--mime-type", path], capture_output=True, text=True, timeout=10)
        mime = done.stdout.strip()
        if done.returncode == 0 and mime != "":
            return mime
    except (OSError, subprocess.TimeoutExpired):
        pass
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def attachment_is_image(mime: str) -> bool:
    return mime in ("image/jpeg", "image/png", "image/gif", "image/webp")


def attachments_by_ticket(db: Connection) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in fetch_all(db, "SELECT * FROM attachments ORDER BY id ASC"):
        grouped.setdefault(row["ticket_key"], []).append(row)
    return grouped


def list_ticket_attachments(db: Connection, key: str) -> list[dict]:
    return fetch_all(db, "SELECT * FROM attachments WHERE ticket_key = :key ORDER BY id ASC", {"key": key})


def attachment_count(db: Connection, key: str) -> int:
    return to_int(fetch_value(db, "SELECT COUNT(*) FROM attachments WHERE ticket_key = :key", {"key": key}))


def store_attachment(db: Connection, key: str, original: str, source: str, directory: str, from_upload: bool = False,
                     max_bytes: int = 8388608, max_count: int = 10) -> dict:
    """Copy a file into $directory and record it. from_upload moves the file (a temporary upload) instead of copying it."""
    require_editable(db, key)
    filename = clean_filename(original)
    if not os.path.isfile(source):
        raise ValueError("The upload failed." if from_upload else "The file was not found.")
    try:
        size = os.path.getsize(source)
    except OSError:
        size = 0
    if size < 1:
        raise ValueError("The file is empty.")
    if size > max_bytes:
        raise ValueError("Each file must be 8MB or smaller.")
    if attachment_count(db, key) >= max_count:
        raise ValueError("A ticket can have 10 files.")
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    except OSError:
        raise RuntimeError("Could not store the file.") from None
    stored = secrets.token_hex(16)
    dest = directory + "/" + stored
    try:
        if from_upload:
            shutil.move(source, dest)
        else:
            shutil.copyfile(source, dest)
    except OSError:
        raise RuntimeError("Could not store the file.") from None
    mime = attachment_mime(dest)
    try:
        cur = db.execute(
            """INSERT INTO attachments (ticket_key, filename, stored_name, mime, size, created_at)
             VALUES (:key, :filename, :stored, :mime, :size, :created) RETURNING id""",
            {"key": key, "filename": filename, "stored": stored, "mime": mime, "size": size, "created": now_iso()},
        )
    except Exception:
        try:
            os.unlink(dest)
        except OSError:
            pass
        raise
    return {"id": int(cur.fetchone()["id"]), "filename": filename, "stored_name": stored, "mime": mime, "size": size}


def delete_attachment(db: Connection, id: int, directory: str) -> None:
    row = fetch_one(db, "SELECT * FROM attachments WHERE id = :id", {"id": id})
    if not row:
        raise ValueError("That file does not exist.")
    require_editable(db, to_str(row["ticket_key"]))
    stored = to_str(row["stored_name"])
    if re.fullmatch(r"[a-f0-9]{32}", stored):
        path = directory + "/" + stored
        if os.path.isfile(path):
            os.unlink(path)
    db.execute("DELETE FROM attachments WHERE id = :id", {"id": id})


def find_attachment(db: Connection, id: int, directory: str) -> dict | None:
    row = fetch_one(db, "SELECT * FROM attachments WHERE id = :id", {"id": id})
    if not row or re.fullmatch(r"[a-f0-9]{32}", to_str(row["stored_name"])) is None:
        return None
    path = directory + "/" + row["stored_name"]
    if not os.path.exists(path) or not os.path.exists(directory):
        return None
    real = os.path.realpath(path)
    root = os.path.realpath(directory)
    if not os.path.isfile(real) or not real.startswith(root + os.sep):
        return None
    row["path"] = real
    return row


def save_uploaded_files(db: Connection, key: str, files: dict, directory: str) -> None:
    """files: the multipart entry for a multiple file input, shaped like PHP's $_FILES entry
    ({name: [...], tmp_name: [...], error: [...]})."""
    if not coerce.isset(files, "name"):
        return
    names = files["name"]
    tmp = get(files, "tmp_name", [])
    errors = get(files, "error", [])
    if not is_array(names):
        names = [names]
        tmp = [tmp]
        errors = [errors]
    for i, name in coerce.items(names):
        error = to_int(get(errors, i, UPLOAD_ERR_NO_FILE))
        if error == UPLOAD_ERR_NO_FILE:
            continue
        if error != UPLOAD_ERR_OK:
            raise ValueError("Each file must be 8MB or smaller." if error in (UPLOAD_ERR_INI_SIZE, UPLOAD_ERR_FORM_SIZE) else "The upload failed.")
        store_attachment(db, key, to_str(name), to_str(get(tmp, i, "")), directory, True)
