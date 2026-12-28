"""Jobs: work for the agents on people's machines (phase 2, step 4).

A GitHub project's tickets are not run by the server. A member's `trun` asks for the next job, gets a brief,
works in its own clone, and reports back. Jobs get a short-lived GitHub App token for that repository when
the App may write; the person's own token is the fallback. The server checks every report through its GitHub
App and never takes the agent's word for it.

Job kinds:
- implement: a to-do ticket. Claimed with a lease; `report done` moves it to in_review with ci_state pending.
- review: an in_review ticket whose CI passed, reviewed by an account that is not its author (except in a
  project with a single approved member). Approval plus merge makes it done; changes requested sends it back.
- draft: a queued requirement draft, offered only when nothing else is ready.
- merge: an approved ticket whose pull request can be merged now (CI passed, mergeable, the head is the commit
  that was approved). Offered first, before everything else: `trun` merges it with `gh pr merge` itself, with
  no agent and no tokens.

The ticket statuses stay the five of the board. The sub-states are columns:
- in_progress + claim_* columns: implementing;
- in_review + ci_state 'pending': awaiting CI;
- in_review + ci_state 'passed' and no reviewer: ready for review;
- in_review + reviewer_* columns: being reviewed;
- in_review + approved_head_sha set: approved, waiting for a merge job (merge_run_id set while one runs). A new
  commit on the pull request voids the approval: the ticket is ready for review again.

Every claim has a lease (JOB_LEASE_SECONDS, default 300; trun beats every 60 s, so a few missed beats are tolerated). `trun` heartbeats while its agent runs; an expired
lease puts the work back (expire_leases, from the worker tick). Each job is one job_runs row, which also
holds the token usage `trun` measured.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import env_value
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock_project, transaction
from ..coerce import to_int, to_str, trim
from .events import log_event

KINDS = ("implement", "review", "draft", "merge")
MERGE_NOT_READY_LIMIT = 10  # not-ready merges since the approval before they count as failures
MERGE_RETRIES = 3
# gh's words for "GitHub was still computing mergeability" or "there is a conflict". A branch-policy refusal
# ("the base branch policy prohibits the merge") is not one of them: that one counts toward MERGE_RETRIES.
_MERGEABILITY_ERROR = re.compile(
    r"conflict|cannot be cleanly created|mergeab(?:le|ility)[^.\n]{0,40}(?:unknown|comput|not (?:yet )?(?:known|ready))"
    r"|still (?:being )?comput|unknown mergeab", re.I)
_CONFLICT_ERROR = re.compile(r"conflict|cannot be cleanly created", re.I)
REVIEW_OUTCOMES = ("approved", "changes_requested", "commented_approve")
GITHUB_TOKEN_KINDS = ("implement", "review", "merge")
GITHUB_TOKEN_MIN_SECONDS = 300  # at most one new token per run every 5 minutes
USAGE_SOURCES = ("measured", "self_reported")
LOG_MAX_BYTES = 256 * 1024
TEST_OUTPUT_MAX_BYTES = 16000
EVIDENCE_LABEL = "Agent-reported test run (not proof; CI is)"
NO_CI_NOTE = "This repository has no CI checks on the pull request."
CLOSED_NOTE = "The pull request was closed without being merged."

CLEAR_CLAIM = "claim_user_id = NULL, claim_machine = '', claim_agent = '', claim_run_id = '', lease_expires_at = ''"
CLEAR_REVIEWER = "reviewer_user_id = NULL, review_run_id = '', review_lease_expires_at = ''"
CLEAR_APPROVAL = ("approved_by_user_id = NULL, approved_head_sha = '', approved_at = '', merge_run_id = '', "
                  "merge_lease_expires_at = ''")
CLEAR_OWNER_WAIT = "owner_wait_note = '', owner_wait_notified = 0"

_PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)/pull/([0-9]+)/?", re.I)
_CONFLICT = re.compile(r"^(<<<<<<<|>>>>>>>)( |$)")


class JobForbidden(PermissionError):
    """The user may not take jobs in that project (403)."""


class JobNotFound(LookupError):
    """No such run, or not the caller's (404)."""


class JobEnded(ValueError):
    """The run has ended (released, reported or expired): its work may be someone else's now (409)."""


class AppReadOnly(ValueError):
    """The GitHub App installation may only read this repository: jobs fall back to the person's token (409)."""

    reason = "app_read_only"


class TokenRateLimited(ValueError):
    """A new GitHub token was already issued for this run in the last 5 minutes (429)."""


class BudgetExceeded(Exception):
    """The user's token budget for the current period is reached: no implement, review or draft job (429).
    status is services/budgets.budget_status()."""

    def __init__(self, status: dict) -> None:
        from .budgets import budget_message

        super().__init__(budget_message(status))
        self.status = status


# --- settings and time -------------------------------------------------------------------------------------

# trun heartbeats every 60 s. Five minutes rides out a few missed beats (a Wi-Fi blip) and frees the ticket of
# an agent whose machine died or slept within about five minutes. Below two minutes one late beat would lose it.
DEFAULT_LEASE_SECONDS = 300
# A job taken with `trun next` (interactive: the user's agent drives trun itself) is only kept alive by the
# agent's own trun calls, so it gets a longer lease than one supervised by `trun work`, which beats every 60 s.
DEFAULT_INTERACTIVE_LEASE_SECONDS = 1800

# The lease length of the handout in progress (next_job sets it for its claims).
_HANDOUT_LEASE: ContextVar[int | None] = ContextVar("handout_lease", default=None)


def interactive_lease_seconds() -> int:
    value = to_int(env_value("INTERACTIVE_LEASE_SECONDS", str(DEFAULT_INTERACTIVE_LEASE_SECONDS)))
    return DEFAULT_INTERACTIVE_LEASE_SECONDS if value < 300 else value


def run_lease_seconds(run: dict) -> int:
    """A run's own lease length (stored at claim time); runs from before the column existed use the default."""
    value = to_int(run.get("lease_seconds") or 0)
    return value if value > 0 else lease_seconds()


def lease_seconds() -> int:
    handout = _HANDOUT_LEASE.get()
    if handout is not None:
        return handout
    value = to_int(env_value("JOB_LEASE_SECONDS", str(DEFAULT_LEASE_SECONDS)))
    return DEFAULT_LEASE_SECONDS if value < 120 else value


def ci_none_minutes() -> int:
    value = to_int(env_value("CI_NONE_MINUTES", "30"))
    return 30 if value < 1 else value


def _utc(now: datetime | None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _stamp(now: datetime) -> str:
    """The app's ISO form (now_iso): 2026-01-01T00:00:00+00:00. Stamps compare as text."""
    return _utc(now).astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _unix(value: str) -> float | None:
    value = trim(to_str(value))
    if value == "":
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


def _new_run_id() -> str:
    return "run_" + secrets.token_urlsafe(24)


# --- projects and people -------------------------------------------------------------------------------------

def project_config(project: dict) -> dict:
    """The project's normalised ticket-runner.yml (the defaults when it was not read yet)."""
    from .project_config import config_json, default_config

    try:
        data = json.loads(to_str(project.get("config_json") or ""))
    except ValueError:
        data = None
    return data if isinstance(data, dict) else config_json(default_config())


def project_takes_jobs(project: dict) -> bool:
    """Jobs are handed out for a GitHub project with the App installed and a valid config. There is no on/off
    switch: an agent that asks for work gets it."""
    return (
        to_str(project.get("github_repo") or "") != ""
        and to_int(project.get("installation_id") or 0) > 0
        and to_str(project.get("config_error") or "") == ""
    )


def approved_member_count(db: Connection, project_id: int) -> int:
    """Owners and members whose membership is approved. The admin is not counted."""
    return to_int(fetch_value(db, "SELECT COUNT(*) FROM project_members WHERE project_id = :p AND status = 'approved'",
                              {"p": project_id}))


def single_member(db: Connection, project_id: int) -> bool:
    """A project with one approved member lets that member's agent review its own tickets."""
    return approved_member_count(db, project_id) == 1


def _job_projects(db: Connection, user: dict, project_id: int | None) -> list[dict]:
    """The projects this user may take jobs in, in the order to try them. Raises JobForbidden."""
    from .members import project_role
    from .users import is_admin

    if project_id is not None:
        if project_role(db, user, int(project_id)) is None:
            raise JobForbidden("You are not a member of that project. Ask to join it first.")
        row = fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": int(project_id)})
        return [row] if row else []
    if is_admin(user):
        return fetch_all(db, "SELECT * FROM projects WHERE github_repo <> '' ORDER BY id")
    rows = fetch_all(db, """SELECT p.* FROM projects p JOIN project_members m ON m.project_id = p.id
                           WHERE m.user_id = :u AND m.status = 'approved' ORDER BY p.id""", {"u": int(user["id"])})
    if not rows:
        raise JobForbidden("You are not a member of any project yet. Ask to join one first.")
    return rows


def _user_brief(db: Connection, user_id: Any) -> dict | None:
    if user_id is None:
        return None
    row = fetch_one(db, "SELECT id, login, avatar_url FROM users WHERE id = :id", {"id": int(user_id)})
    if row is None:
        return None
    return {"id": int(row["id"]), "login": str(row["login"]), "avatar_url": str(row.get("avatar_url") or "")}


def _login(db: Connection, user_id: Any) -> str:
    found = _user_brief(db, user_id)
    return found["login"] if found else ""


# --- usage -------------------------------------------------------------------------------------------------------

USAGE_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def clean_usage(usage: Any) -> dict[str, Any] | None:
    """The usage columns to store, from {input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
    cost_usd?, model?, source: measured|self_reported}. Values are the run's running totals, not deltas.
    None when no usage was sent. Raises ValueError for a bad value."""
    if usage is None:
        return None
    if not isinstance(usage, dict):
        raise ValueError("usage must be an object.")
    out: dict[str, Any] = {}
    for name in USAGE_TOKENS:
        value = usage.get(name, 0)
        if value is None:
            value = 0
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 10**12:
            raise ValueError(f"usage.{name} must be a whole number of tokens.")
        out[name] = value
    cost = usage.get("cost_usd")
    if cost is not None:
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0 or cost > 10**7:
            raise ValueError("usage.cost_usd must be a positive number.")
        out["cost_usd"] = float(cost)
    model = usage.get("model")
    if model is not None:
        model = trim(to_str(model))
        if len(model) > 100:
            raise ValueError("usage.model must be 100 characters or fewer.")
        out["model"] = model
    source = to_str(usage.get("source") or "measured")
    if source not in USAGE_SOURCES:
        raise ValueError("usage.source must be measured or self_reported.")
    out["usage_source"] = source
    return out


def _store_usage(db: Connection, run_id: str, usage: dict[str, Any] | None) -> None:
    if not usage:
        return
    sets = ", ".join(f"{k} = :{k}" for k in usage)
    db.execute(f"UPDATE job_runs SET {sets} WHERE id = :run", {**usage, "run": run_id})


def usage_out(row: dict) -> dict:
    tokens = {k: to_int(row.get(k) or 0) for k in USAGE_TOKENS}
    return {**tokens, "total_tokens": sum(tokens.values()),
            "cost_usd": None if row.get("cost_usd") is None else float(row["cost_usd"]),
            "model": str(row.get("model") or ""), "source": str(row.get("usage_source") or "unavailable")}


def ticket_usage_totals(db: Connection, keys: list[str] | None = None) -> dict[str, dict]:
    """{ticket_key: {input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, total_tokens, cost_usd,
    runs}} over every job run of the ticket (implement and review)."""
    rows = fetch_all(db, """SELECT ticket_key, COUNT(*) AS runs, SUM(input_tokens) AS input_tokens,
                              SUM(output_tokens) AS output_tokens, SUM(cache_read_tokens) AS cache_read_tokens,
                              SUM(cache_write_tokens) AS cache_write_tokens, SUM(cost_usd) AS cost_usd
                            FROM job_runs WHERE ticket_key <> '' GROUP BY ticket_key""")
    out: dict[str, dict] = {}
    wanted = None if keys is None else set(keys)
    for r in rows:
        key = str(r["ticket_key"])
        if wanted is not None and key not in wanted:
            continue
        tokens = {k: to_int(r.get(k) or 0) for k in USAGE_TOKENS}
        out[key] = {**tokens, "total_tokens": sum(tokens.values()), "runs": to_int(r["runs"]),
                    "cost_usd": None if r.get("cost_usd") is None else round(float(r["cost_usd"]), 4)}
    return out


# --- runs ---------------------------------------------------------------------------------------------------------

def _own_run(db: Connection, user: dict, run_id: str, open_only: bool = True, lock: bool = True) -> dict:
    """The caller's run. Inside a transaction (and unless lock=False) the run's project handout lock is taken
    first and the run is read again under it, so a report and a handout or a lease expiry never interleave."""
    run = fetch_one(db, "SELECT * FROM job_runs WHERE id = :id", {"id": to_str(run_id)})
    if run is not None and lock and db.in_transaction:
        lock_project(db, int(run["project_id"]))
        run = fetch_one(db, "SELECT * FROM job_runs WHERE id = :id FOR UPDATE", {"id": to_str(run_id)})
    if run is None or int(run["user_id"]) != int(user["id"]):
        raise JobNotFound("That job does not exist.")
    if open_only and to_str(run["ended_at"]) != "":
        raise JobEnded("This job has ended (" + (to_str(run["outcome"]) or "closed") + "). Ask for the next job.")
    return run


def _close_run(db: Connection, run_id: str, outcome: str, now: datetime, note: str = "") -> None:
    db.execute("UPDATE job_runs SET ended_at = :now, outcome = :o, note = :note WHERE id = :id AND ended_at = ''",
               {"now": _stamp(now), "o": outcome, "note": note[:2000], "id": run_id})


def run_out(run: dict) -> dict:
    return {
        "run_id": str(run["id"]), "kind": str(run["kind"]), "project_id": int(run["project_id"]),
        "ticket_key": str(run.get("ticket_key") or ""), "draft_id": run.get("draft_id"),
        "machine": str(run.get("machine") or ""), "agent": str(run.get("agent") or ""),
        "started_at": str(run["started_at"]), "last_heartbeat": str(run.get("last_heartbeat") or ""),
        "lease_expires_at": str(run.get("lease_expires_at") or ""), "ended_at": str(run.get("ended_at") or ""),
        "outcome": str(run.get("outcome") or ""), "usage": usage_out(run),
    }


def my_runs(db: Connection, user: dict) -> list[dict]:
    """The caller's open runs, oldest first."""
    rows = fetch_all(db, "SELECT * FROM job_runs WHERE user_id = :u AND ended_at = '' ORDER BY started_at, id",
                     {"u": int(user["id"])})
    return [run_out(r) for r in rows]


def _log_path_key(run: dict) -> str:
    key = to_str(run.get("ticket_key") or "")
    return key if key != "" else "draft-" + str(to_int(run.get("draft_id") or 0))


_LOG_LOCKS: dict[str, threading.Lock] = {}
_LOG_LOCKS_GUARD = threading.Lock()


def _log_file_lock(path: str) -> threading.Lock:
    with _LOG_LOCKS_GUARD:
        lock = _LOG_LOCKS.get(path)
        if lock is None:
            lock = threading.Lock()
            _LOG_LOCKS[path] = lock
        return lock


def _append_file(key: str, text: str) -> None:
    from .runner import ticket_agent_file

    path = ticket_agent_file(key, "log")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with _log_file_lock(path):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)


# --- next job ------------------------------------------------------------------------------------------------------

def _clean_label(value: Any, name: str, limit: int = 80) -> str:
    text = trim(re.sub(r"\s+", " ", to_str(value or "")))
    text = "".join(ch for ch in text if ch.isprintable())
    if len(text) > limit:
        raise ValueError(f"{name} must be {limit} characters or fewer.")
    return text


def eligible_reviews(db: Connection, project_id: int, user_id: int, solo: bool, can: Any = None) -> list[dict]:
    """In-review tickets ready for this user to review, oldest green CI first: CI passed, nobody reviewing, not
    approved yet, not authored by this user (unless the project has a single member), and needing nothing for
    its hands-on test that this agent cannot do (`can`: TEST_NEEDS names; None, from an older trun, is none)."""
    from .tickets import ticket_test_needs
    sql = """SELECT * FROM tickets WHERE project_id = :p AND status = 'in_review' AND ci_state = 'passed'
             AND reviewer_user_id IS NULL AND approved_head_sha = ''"""
    if not solo:
        sql += " AND (author_user_id IS NULL OR author_user_id <> :u)"
    sql += " ORDER BY ci_since ASC, id ASC"
    able = set(clean_can(can))
    return [t for t in fetch_all(db, sql, {"p": project_id, "u": int(user_id)}) if set(ticket_test_needs(t)) <= able]


def clean_can(can: Any) -> list[str]:
    """What the agent asking for jobs can do (TEST_NEEDS names). Names this server does not know are ignored, so
    a newer trun still works."""
    from .tickets import TEST_NEEDS

    if not isinstance(can, (list, tuple)):
        return []
    return [n for n in TEST_NEEDS if n in {to_str(c).strip().lower() for c in can}]


def last_finished_kind(db: Connection, user_id: int, project_id: int) -> str:
    return to_str(fetch_value(db, """SELECT kind FROM job_runs WHERE user_id = :u AND project_id = :p AND ended_at <> ''
                                    AND kind IN ('implement', 'review') ORDER BY ended_at DESC, seq DESC LIMIT 1""",
                              {"u": int(user_id), "p": int(project_id)}) or "")


def next_job(db: Connection, user: dict, machine: str, agent: str, kinds: Any = KINDS,
             project_id: int | None = None, now: datetime | None = None, interactive: bool = False,
             can: Any = None, model: Any = "", review_model: Any = "", usage_limit_until: Any = "") -> dict | None:
    """Claim the next job for this user, or None when there is nothing to do. One transaction, so two agents
    never get the same job.

    - Reviews come first when the project has at least review_threshold of them waiting (the oldest first), or
      when no other member's agent is connected and this user can review something waiting (drain reviews before
      new tickets).
    - Otherwise the kinds alternate: after an implementation a review, after a review (or with no history) an
      implementation; when the preferred kind has nothing, the other.
    - A draft only when there is neither.
    - A merge before all of them: it is cheap and needs no agent.

    When the user's token budget for a project is reached (services/budgets.py), only merge jobs are handed out
    there; with none, BudgetExceeded instead of None (when the caller asked for any other kind)."""
    from .budgets import BLOCKED_KINDS, budget_status, token_jobs_blocked

    now = _utc(now)
    machine = _clean_label(machine, "machine")
    agent = _clean_label(agent, "agent", 40)
    model = _clean_label(model, "model", 100)
    review_model = _clean_label(review_model, "review_model", 100)
    uid = int(user["id"])
    wanted_all = list(KINDS) if kinds is None else [to_str(k) for k in kinds]
    for kind in wanted_all:
        if kind not in KINDS:
            raise ValueError("kinds must be implement, review, draft or merge.")
    wanted = list(wanted_all)
    budget = None
    blocked = False
    if project_id is not None:
        budget = budget_status(db, uid, int(project_id), now)
        blocked = budget["exceeded"] and any(k in BLOCKED_KINDS for k in wanted)
        if budget["exceeded"]:
            wanted = [k for k in wanted if k not in BLOCKED_KINDS]
    # Asked of GitHub before the handout locks anything: projects whose repository this person cannot push to.
    cannot_push = _projects_without_push(db, user, project_id)
    if not interactive:
        from .presence import BUDGET, READY, USAGE_LIMIT, seen

        over = budget["exceeded"] if budget is not None else False
        if project_id is None:  # whatever it asks for: over budget, trun asks for merges only
            projects = [p for p in _job_projects(db, user, None) if int(p["id"]) not in cannot_push]
            working = [p for p in projects if project_takes_jobs(p)]
            over = bool(working) and all(token_jobs_blocked(db, uid, int(p["id"]), now) for p in working)
        until = to_str(usage_limit_until or "").strip()[:40]
        if until:
            state = USAGE_LIMIT
        elif over:
            state = BUDGET
        else:
            state = READY
        seen(db, uid, machine, agent, now, project_id=project_id, state=state, can=clean_can(can),
             limit_until=until)
    token = _HANDOUT_LEASE.set(interactive_lease_seconds() if interactive else None)
    try:
        job = _next_job(db, user, machine, agent, wanted, project_id, now, clean_can(can), cannot_push,
                        model, review_model)
    finally:
        _HANDOUT_LEASE.reset(token)
    if job is None and blocked and budget is not None:
        raise BudgetExceeded(budget)
    if job is None and project_id is None and any(k in BLOCKED_KINDS for k in wanted_all):
        projects = [p for p in _job_projects(db, user, None) if int(p["id"]) not in cannot_push]
        working = [p for p in projects if project_takes_jobs(p)]
        if working and all(token_jobs_blocked(db, uid, int(p["id"]), now) for p in working):
            raise BudgetExceeded(budget_status(db, uid, int(working[0]["id"]), now))
    return job


def _projects_without_push(db: Connection, user: dict, project_id: int | None) -> set[int]:
    """Ids of this person's projects whose GitHub repository they cannot push to (services/repo_access.py): their
    agent could clone or push nothing there. When that is every project they could work in, JobForbidden says
    whom to ask. Unknown (GitHub could not be asked) lets them through. When the App may write, the person's
    own access is not used."""
    from .repo_access import NONE, READ, app_may_write, no_access_message, project_access

    projects = [p for p in _job_projects(db, user, project_id) if to_str(p.get("github_repo") or "") != ""]
    login = to_str(user.get("login") or "")
    denied: dict[int, tuple[str, str]] = {}
    for project in projects:
        if app_may_write(project):
            continue
        level = project_access(project, login)
        if level in (READ, NONE):
            denied[int(project["id"])] = (to_str(project["github_repo"]), level)
    if projects and len(denied) == len(projects):
        repo, level = next(iter(denied.values()))
        raise JobForbidden(no_access_message(repo, login, level))
    return set(denied)


def _model_for_kind(kind: str, model: str, review_model: str) -> str:
    """The model stored on this run: reviews use review_model when set, merges use none."""
    if kind == "merge":
        return ""
    if kind == "review":
        return review_model or model
    return model


def _next_job(db: Connection, user: dict, machine: str, agent: str, wanted: list[str],
              project_id: int | None, now: datetime, can: list[str] | None = None,
              cannot_push: set[int] | None = None, model: str = "", review_model: str = "") -> dict | None:
    uid = int(user["id"])
    expire_leases(db, now)  # its own transaction, before the handout takes any project lock
    with transaction(db):
        projects = [p for p in _job_projects(db, user, project_id) if int(p["id"]) not in (cannot_push or set())]
        # One handout at a time per project: the project locks (in id order) before anything is read, so two
        # agents never get the same ticket, review, merge or draft.
        lock_project(db, *[p["id"] for p in projects if project_takes_jobs(p)])
        for project in projects:
            if not project_takes_jobs(project):
                continue
            pid = int(project["id"])
            if "merge" in wanted:
                job = _claim_merge(db, user, project, machine, agent, now)
                if job is not None:
                    return job
            from .budgets import BLOCKED_KINDS, token_jobs_blocked

            if any(k in BLOCKED_KINDS for k in wanted) and token_jobs_blocked(db, uid, pid, now):
                continue
            solo = single_member(db, pid)
            # The author's own agent reviews when no other member's agent is connected to take it.
            alone = solo
            if not alone and "review" in wanted:
                from .presence import other_reviewer_connected

                alone = not other_reviewer_connected(db, pid, uid, now)
            reviews = eligible_reviews(db, pid, uid, alone, can) if "review" in wanted else []
            threshold = max(1, to_int(project.get("review_threshold") or 3))
            if reviews and (alone or len(reviews) >= threshold):
                order = ["review", "implement"]
            elif last_finished_kind(db, uid, pid) == "implement":
                order = ["review", "implement"]
            else:
                order = ["implement", "review"]
            for kind in [k for k in order if k in wanted] + (["draft"] if "draft" in wanted else []):
                job = None
                if kind == "implement":
                    job = _claim_implement(db, user, project, machine, agent, now, _model_for_kind(kind, model, review_model))
                elif kind == "review":
                    job = _claim_review(db, user, project, reviews, machine, agent, now, solo,
                                        _model_for_kind(kind, model, review_model))
                else:
                    job = _claim_draft(db, user, project, machine, agent, now, _model_for_kind(kind, model, review_model))
                if job is not None:
                    return job
    return None


def _insert_run(db: Connection, run_id: str, kind: str, project_id: int, user: dict, machine: str, agent: str,
                now: datetime, lease: str, ticket_key: str = "", draft_id: int | None = None,
                model: str = "") -> None:
    db.execute(
        """INSERT INTO job_runs (id, kind, project_id, ticket_key, draft_id, user_id, machine, agent, model, started_at,
              last_heartbeat, lease_expires_at, lease_seconds)
           VALUES (:id, :kind, :p, :key, :draft, :u, :machine, :agent, :model, :now, :now, :lease, :len)""",
        {"id": run_id, "kind": kind, "p": project_id, "key": ticket_key, "draft": draft_id, "u": int(user["id"]),
         "machine": machine, "agent": agent, "model": model, "now": _stamp(now), "lease": lease, "len": lease_seconds()},
    )


def _claim_implement(db: Connection, user: dict, project: dict, machine: str, agent: str,
                     now: datetime, model: str = "") -> dict | None:
    from .tickets import claim_next_ticket

    run_id = _new_run_id()
    lease = _stamp(now + timedelta(seconds=lease_seconds()))
    ticket = claim_next_ticket(db, [int(project["id"])], user_id=int(user["id"]), claim={
        "claim_user_id": int(user["id"]), "claim_machine": machine, "claim_agent": agent,
        "claim_run_id": run_id, "lease_expires_at": lease,
    })
    if ticket is None:
        return None
    key = str(ticket["ticket_key"])
    _insert_run(db, run_id, "implement", int(project["id"]), user, machine, agent, now, lease, ticket_key=key,
                model=model)
    log_event(db, int(project["id"]), key, user, "job_claimed", {"kind": "implement", "run_id": run_id,
                                                                  "machine": machine, "agent": agent})
    job = _job_out(db, "implement", run_id, project, lease, ticket=ticket, user=user)
    _append_file(key, "[" + _stamp(now) + "] " + key + " started\n")  # after the brief, which quotes the earlier chat
    return job


def _claim_review(db: Connection, user: dict, project: dict, reviews: list[dict], machine: str, agent: str,
                  now: datetime, solo: bool, model: str = "") -> dict | None:
    run_id = _new_run_id()
    lease = _stamp(now + timedelta(seconds=lease_seconds()))
    for ticket in reviews:
        cur = db.execute(
            """UPDATE tickets SET reviewer_user_id = :u, review_run_id = :run, review_lease_expires_at = :lease
               WHERE id = :id AND status = 'in_review' AND ci_state = 'passed' AND reviewer_user_id IS NULL""",
            {"u": int(user["id"]), "run": run_id, "lease": lease, "id": int(ticket["id"])},
        )
        if cur.rowcount != 1:
            continue
        key = str(ticket["ticket_key"])
        _insert_run(db, run_id, "review", int(project["id"]), user, machine, agent, now, lease, ticket_key=key,
                    model=model)
        log_event(db, int(project["id"]), key, user, "job_claimed", {"kind": "review", "run_id": run_id,
                                                                      "machine": machine, "agent": agent})
        ticket.update({"reviewer_user_id": int(user["id"]), "review_run_id": run_id, "review_lease_expires_at": lease})
        # GitHub does not let an account approve its own pull request: reviewing its own, the agent comments.
        # When the App may write, jobs use the App token, so the pull request and the review are both the App.
        from .repo_access import app_may_write

        own = solo or to_int(ticket.get("author_user_id") or 0) == int(user["id"]) or app_may_write(project)
        job = _job_out(db, "review", run_id, project, lease, ticket=ticket, user=user, solo=own)
        _append_file(key, "[" + _stamp(now) + "] Review by " + str(user.get("login") or "") + " started.\n")
        return job
    return None


def _claim_draft(db: Connection, user: dict, project: dict, machine: str, agent: str,
                 now: datetime, model: str = "") -> dict | None:
    draft = fetch_one(db, "SELECT * FROM drafts WHERE project_id = :p AND status = 'queued' ORDER BY id LIMIT 1",
                      {"p": int(project["id"])})
    if draft is None:
        return None
    cur = db.execute("""UPDATE drafts SET status = 'running', pid = 0, error = '', result = '', started_at = :now,
                          updated_at = :now WHERE id = :id AND status = 'queued'""",
                     {"now": _stamp(now), "id": int(draft["id"])})
    if cur.rowcount != 1:
        return None
    run_id = _new_run_id()
    lease = _stamp(now + timedelta(seconds=lease_seconds()))
    _insert_run(db, run_id, "draft", int(project["id"]), user, machine, agent, now, lease, draft_id=int(draft["id"]),
                model=model)
    log_event(db, int(project["id"]), "", user, "job_claimed", {"kind": "draft", "run_id": run_id,
                                                                 "draft_id": int(draft["id"]), "machine": machine})
    return _job_out(db, "draft", run_id, project, lease, draft=draft, user=user)


def _ticket_pr_rows(db: Connection, ticket: dict) -> list[tuple[str, dict]] | None:
    """[(url, pr_state row)] for every pull request of the ticket, or None when one is not known yet."""
    from .github_sync import pr_state_row
    from .review import ticket_pr_list

    out: list[tuple[str, dict]] = []
    for url in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
        parsed = _parse_pr_url(url)
        found = pr_state_row(db, parsed[0], parsed[1]) if parsed else None
        if found is None:
            return None
        out.append((url, found))
    return out or None


def mergeable_now(db: Connection, ticket: dict) -> list[tuple[str, dict]] | None:
    """The pull requests a merge job merges, when the approved ticket can be merged now: CI passed (the ticket's
    ci_state and the stored checks of the head commit), no merge job holds it, every pull request is known, its head is still the approved commit, and each one not merged
    yet is open and mergeable. None otherwise."""
    approved = to_str(ticket.get("approved_head_sha") or "")
    if (to_str(ticket.get("status")) != "in_review" or approved == "" or to_str(ticket.get("ci_state")) != "passed"
            or to_str(ticket.get("merge_run_id") or "") != "" or ticket.get("reviewer_user_id") is not None):
        return None
    rows = _ticket_pr_rows(db, ticket)
    if rows is None or ",".join(str(r.get("head_sha") or "") for _, r in rows) != approved:
        return None
    todo = [(u, r) for u, r in rows if not r.get("merged")]
    if not todo:
        return None
    # mergeable null means GitHub has not computed it yet: offer the merge anyway. `gh pr merge
    # --match-head-commit` refuses a conflict or a moved head, and report_merge refreshes the state then.
    if any(str(r.get("state") or "") != "open" or r.get("mergeable") == 0 for _, r in todo):
        return None
    project = fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": to_int(ticket.get("project_id") or 0)})
    required = _required_checks(project) if project else []
    if any(ci_verdict(r.get("checks") or {}, required)[0] != "passed" for _, r in todo):
        return None  # the stored ci_state can lag behind a commit pushed during the review
    from .github_sync import waiting_for_required_review

    if any(waiting_for_required_review(r, True) for _, r in todo):
        return None  # GitHub still needs a person's review (CODEOWNERS or branch protection)
    if to_str(ticket.get("owner_wait_note") or "") != "":
        return None
    return todo


def _claim_merge(db: Connection, user: dict, project: dict, machine: str, agent: str,
                 now: datetime) -> dict | None:
    """Any approved member may merge an approved pull request: the oldest approval first."""
    candidates = fetch_all(db, """SELECT * FROM tickets WHERE project_id = :p AND status = 'in_review'
                                  AND approved_head_sha <> '' AND ci_state = 'passed' AND merge_run_id = ''
                                  ORDER BY approved_at ASC, id ASC""", {"p": int(project["id"])})
    for ticket in candidates:
        pulls = mergeable_now(db, ticket)
        if pulls is None:
            continue
        run_id = _new_run_id()
        lease = _stamp(now + timedelta(seconds=lease_seconds()))
        cur = db.execute("""UPDATE tickets SET merge_run_id = :run, merge_lease_expires_at = :lease
                            WHERE id = :id AND status = 'in_review' AND merge_run_id = '' AND approved_head_sha = :sha""",
                         {"run": run_id, "lease": lease, "id": int(ticket["id"]), "sha": ticket["approved_head_sha"]})
        if cur.rowcount != 1:
            continue
        key = str(ticket["ticket_key"])
        _insert_run(db, run_id, "merge", int(project["id"]), user, machine, agent, now, lease, ticket_key=key)
        if any(r.get("mergeable") is None for _, r in pulls):
            db.execute("UPDATE job_runs SET mergeable_unknown = 1 WHERE id = :id", {"id": run_id})
        log_event(db, int(project["id"]), key, user, "job_claimed", {"kind": "merge", "run_id": run_id,
                                                                      "machine": machine, "agent": agent})
        ticket.update({"merge_run_id": run_id, "merge_lease_expires_at": lease})
        return _job_out(db, "merge", run_id, project, lease, ticket=ticket, user=user, pulls=pulls)
    return None


def _ticket_job_fields(db: Connection, ticket: dict) -> dict:
    from .review import ticket_pr_list
    from .tickets import list_ticket_attachments
    from .workitems import ticket_acceptance_ids, ticket_dependencies, ticket_requirement_ids

    key = str(ticket["ticket_key"])
    return {
        "key": key,
        "summary": str(ticket["summary"]),
        "description": str(ticket["description"]),
        "status": str(ticket["status"]),
        "branch": key,
        "pr_urls": ticket_pr_list(to_str(ticket.get("pr_urls") or "")),
        "depends_on": ticket_dependencies(ticket),
        "acceptance_criteria": ticket_acceptance_ids(ticket),
        "requirements": ticket_requirement_ids(ticket),
        "review_rounds": to_int(ticket.get("review_rounds") or 0),
        "max_minutes": to_int(ticket.get("max_minutes") or 0) or None,
        "files": [{"id": int(f["id"]), "filename": str(f["filename"]), "url": "/api/files/" + str(int(f["id"]))}
                  for f in list_ticket_attachments(db, key)],
    }


def _job_out(db: Connection, kind: str, run_id: str, project: dict, lease: str, ticket: dict | None = None,
             draft: dict | None = None, user: dict | None = None, solo: bool = False,
             pulls: list[tuple[str, dict]] | None = None) -> dict:
    from .briefs import draft_brief, implement_brief, review_brief

    config = project_config(project)
    out: dict[str, Any] = {
        "run_id": run_id,
        "kind": kind,
        "project": {"id": int(project["id"]), "name": str(project["name"]), "github_repo": str(project["github_repo"]),
                    "base_branch": str(project.get("base_branch") or "main")},
        "lease_expires_at": lease,
        "lease_seconds": lease_seconds(),
        "config": config,
    }
    if ticket is not None:
        out["ticket"] = _ticket_job_fields(db, ticket)
    if kind == "implement":
        out["brief"] = implement_brief(db, project, ticket or {}, config)
    elif kind == "review":
        out["review_mode"] = "comment" if solo else "approve"
        out["merge_method"] = str((config.get("review") or {}).get("merge_method") or "merge")
        out["brief"] = review_brief(db, project, ticket or {}, config, solo)
    elif kind == "merge":
        method = str((config.get("review") or {}).get("merge_method") or "merge")
        pull_requests = [{"pr_url": u, "head_sha": str(r.get("head_sha") or "")} for u, r in pulls or []]
        out["merge_method"] = method
        out["pr_url"] = pull_requests[0]["pr_url"] if pull_requests else ""
        out["head_sha"] = pull_requests[0]["head_sha"] if pull_requests else ""
        out["pull_requests"] = pull_requests
        key = to_str((ticket or {}).get("ticket_key"))
        out["brief"] = ("# Merge " + key + "\n\nThe pull request was approved and CI passed. `trun` merges it itself, with no agent:\n\n"
                        + "".join("    gh pr merge " + p["pr_url"] + " --" + method + " --match-head-commit " + p["head_sha"] + "\n"
                                  for p in pull_requests)
                        + "\nthen reports `trun report merge --merged` (or the error).\n"
                        + "\nWhen the merge is refused because a code owner's review is required, report approved without merging:\n\n"
                        + "    trun report review --approved\n\n"
                        + "and stop. Do not try to get around it, do not change CODEOWNERS or the rule, do not ask for the approval in a loop.\n")
    else:
        assert draft is not None
        from .drafts import draft_requirement_ids

        out["draft"] = {"id": int(draft["id"]), "requirement_ids": draft_requirement_ids(draft),
                        "note": str(draft.get("note") or "")}
        out["brief"] = draft_brief(db, project, draft, config)
    return out


# --- heartbeat, log, release ---------------------------------------------------------------------------------------

def github_token(db: Connection, user: dict, run_id: str, lookup: Any = None, now: datetime | None = None) -> dict:
    """A short-lived GitHub App installation token for this run's repository. {token, expires_at}.

    Only the caller's own open implement, review or merge run, in a project with a repository. The token is
    limited to that one repository. When the installation may only read, AppReadOnly. At most one new token
    per run every 5 minutes. The token is never stored and never written to the ticket history."""
    from .github_app import GitHubAppError, permissions_may_write, split_repo

    now = _utc(now)
    run = _own_run(db, user, run_id)
    kind = to_str(run["kind"])
    if kind not in GITHUB_TOKEN_KINDS:
        raise ValueError("A GitHub token is only for an implement, review or merge job.")
    project = _project_of(db, run)
    repo = to_str(project.get("github_repo") or "")
    inst = to_int(project.get("installation_id") or 0)
    if repo == "" or inst <= 0:
        raise ValueError("This project has no GitHub repository.")
    last = _unix(to_str(run.get("github_token_at") or ""))
    if last is not None and now.timestamp() - last < GITHUB_TOKEN_MIN_SECONDS:
        raise TokenRateLimited("A GitHub token was already issued for this job. Try again in a few minutes.")
    owner, name = split_repo(repo)
    with _App(lookup) as client:
        try:
            found = client.find_installation(owner, name)
        except GitHubAppError as e:
            raise ValueError("Could not ask GitHub for a token: " + str(e)) from None
        if found is None:
            raise ValueError("The GitHub App is not installed on " + repo + ".")
        if found.get("permissions") and not permissions_may_write(found.get("permissions")):
            raise AppReadOnly("The GitHub App may only read " + repo + ".")
        try:
            issued = client.job_installation_token(inst, name)
        except GitHubAppError as e:
            if e.status in (403, 422):
                raise AppReadOnly("The GitHub App may only read " + repo + ".") from None
            raise ValueError("Could not ask GitHub for a token: " + str(e)) from None
    token = str(issued.get("token") or "")
    if token == "":
        raise ValueError("GitHub did not return an installation token.")
    if issued.get("permissions") and not permissions_may_write(issued.get("permissions")):
        raise AppReadOnly("The GitHub App may only read " + repo + ".")
    stamp = _stamp(now)
    db.execute("UPDATE job_runs SET github_token_at = :now, github_token_app = 1 WHERE id = :id",
               {"now": stamp, "id": run_id})
    log_event(db, int(project["id"]), to_str(run.get("ticket_key") or ""), user, "github_token",
              {"run_id": run_id, "kind": kind})
    return {"token": token, "expires_at": str(issued.get("expires_at") or "")}


def heartbeat(db: Connection, user: dict, run_id: str, usage: Any = None, now: datetime | None = None) -> dict:
    """Extend the lease and store the usage totals so far. Refused when the run ended or is not the caller's."""
    now = _utc(now)
    cleaned = clean_usage(usage)
    with transaction(db):
        run = _own_run(db, user, run_id, lock=False)  # conditional updates of its own rows only
        lease = _stamp(now + timedelta(seconds=run_lease_seconds(run)))
        if run_lease_seconds(run) == lease_seconds():  # a `trun work` loop, not a `trun next` session
            from .presence import seen

            seen(db, int(user["id"]), to_str(run.get("machine") or ""), to_str(run.get("agent") or ""), now)
        db.execute("UPDATE job_runs SET last_heartbeat = :now, lease_expires_at = :lease WHERE id = :id",
                   {"now": _stamp(now), "lease": lease, "id": run_id})
        _store_usage(db, run_id, cleaned)
        if run["kind"] == "implement":
            held = db.execute("""UPDATE tickets SET lease_expires_at = :lease
                                 WHERE ticket_key = :key AND status = 'in_progress' AND claim_run_id = :run""",
                              {"lease": lease, "key": run["ticket_key"], "run": run_id}).rowcount == 1
        elif run["kind"] == "review":
            held = db.execute("""UPDATE tickets SET review_lease_expires_at = :lease
                                 WHERE ticket_key = :key AND review_run_id = :run""",
                              {"lease": lease, "key": run["ticket_key"], "run": run_id}).rowcount == 1
        elif run["kind"] == "merge":
            held = db.execute("""UPDATE tickets SET merge_lease_expires_at = :lease
                                 WHERE ticket_key = :key AND merge_run_id = :run AND status = 'in_review'""",
                              {"lease": lease, "key": run["ticket_key"], "run": run_id}).rowcount == 1
        else:
            held = fetch_one(db, "SELECT 1 AS x FROM drafts WHERE id = :id AND status = 'running'",
                             {"id": to_int(run["draft_id"])}) is not None
        if not held:
            # The work is no longer this run's (an owner stopped it, or it was settled meanwhile).
            _close_run(db, run_id, "lost", now)
            lost = True
        else:
            lost = False
    if lost:
        raise JobEnded("This job is no longer yours. Stop the agent and ask for the next job.")
    return {"run_id": run_id, "lease_expires_at": lease}


def final_usage(db: Connection, user: dict, run_id: str, usage: Any, now: datetime | None = None) -> dict:
    """The run's usage totals after it ended: `trun` reads the agent's last turn (after the agent reported) only
    when the agent exits. Allowed on the caller's own run, open or ended within the last hour. Each count only
    grows: totals are running totals."""
    now = _utc(now)
    cleaned = clean_usage(usage)
    run = _own_run(db, user, run_id, open_only=False)
    ended = _unix(to_str(run.get("ended_at") or ""))
    if ended is not None and now.timestamp() - ended > 3600:
        raise JobEnded("This job ended more than an hour ago; its usage is final.")
    if cleaned:
        for name in USAGE_TOKENS:
            cleaned[name] = max(int(cleaned[name]), to_int(run.get(name) or 0))
        if cleaned.get("cost_usd") is not None and run.get("cost_usd") is not None:
            cleaned["cost_usd"] = max(float(cleaned["cost_usd"]), float(run["cost_usd"]))
        with transaction(db):
            _store_usage(db, run_id, cleaned)
    return {"run_id": run_id, "usage": usage_out(fetch_one(db, "SELECT * FROM job_runs WHERE id = :id", {"id": run_id}) or {})}


LOG_AFTER_END_SECONDS = 600


def append_log(db: Connection, user: dict, run_id: str, lines: Any, now: datetime | None = None) -> dict:
    """Append agent output lines to the ticket's agent log (the chat view reads it). At most 256 KB a call.
    A run that ended in the last 10 minutes still takes lines: the agent's last words come after its report."""
    run = _own_run(db, user, run_id, open_only=False)
    ended = _unix(to_str(run.get("ended_at") or ""))
    if ended is not None and _utc(now).timestamp() - ended > LOG_AFTER_END_SECONDS:
        raise JobEnded("This job has ended (" + (to_str(run["outcome"]) or "closed") + "). Ask for the next job.")
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise ValueError("lines must be a list of strings.")
    from .log_scrub import scrub_log_chunk, scrub_shared
    from .runner import ticket_agent_file

    scrubbed = [scrub_shared(line.rstrip("\r\n")) for line in lines]
    text = "".join(line + "\n" for line in scrubbed)
    size = len(text.encode("utf-8"))
    if size > LOG_MAX_BYTES:
        raise ValueError(f"Send at most {LOG_MAX_BYTES // 1024} KB of log a call.")
    if text != "":
        key = _log_path_key(run)
        path = ticket_agent_file(key, "log")
        with _log_file_lock(path):
            existing = ""
            try:
                with open(path, encoding="utf-8") as fh:
                    existing = fh.read()
            except FileNotFoundError:
                existing = ""
            combined = scrub_log_chunk(existing + text)
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(combined)
            os.replace(tmp, path)
    return {"run_id": run_id, "bytes": size}


def release(db: Connection, user: dict, run_id: str, reason: str = "", usage: Any = None,
            now: datetime | None = None, usage_limit: bool = False) -> dict:
    """Give a job back: an implementation goes back to to-do (its branch and pull request stay), a review frees
    the ticket for another reviewer, a draft goes back to the queue, a merge waits for the next member's trun.
    A usage-limit release writes the short reason as the note and does not count as a failed attempt."""
    now = _utc(now)
    cleaned = clean_usage(usage)
    from .log_scrub import scrub_shared

    reason = scrub_shared(trim(to_str(reason)))[:1000]
    with transaction(db):
        run = _own_run(db, user, run_id)
        _store_usage(db, run_id, cleaned)
        login = to_str(user.get("login") or "")
        if usage_limit:
            line = reason or "The agent's usage limit was reached."
        else:
            line = ("Released by " + login + (": " + reason if reason else "") + ". "
                    "Continue the existing branch and pull request. Do not start the ticket over.")
        _put_back(db, run, now, line, user)
        _close_run(db, run_id, "released", now, reason)
        log_event(db, int(run["project_id"]), to_str(run["ticket_key"]), user, "job_released",
                  {"kind": run["kind"], "run_id": run_id, "reason": reason})
    return {"run_id": run_id, "notice": "Released."}


def last_agent_output(key: str, entries: int = 6, limit: int = 1500) -> str:
    """The last few things the agent said or ran, from the end of the ticket's agent log, for a note that says
    why a ticket stopped. Empty when there is no log."""
    from .runner import ticket_agent_file, ticket_chat_entries

    path = ticket_agent_file(key, "log")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 64 * 1024))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if size > 64 * 1024:
        raw = raw.split("\n", 1)[-1]
    lines = []
    for entry in ticket_chat_entries(raw):
        text = trim(entry["text"])
        if entry["role"] == "you" or (entry["role"] == "note" and all(re.fullmatch(r"\[[^\]]+\] \S+ started", x) for x in text.splitlines())):
            continue
        if text:
            lines.append(("$ " if entry["role"] == "tool" else "") + (text if len(text) <= 400 else text[:400] + "…"))
    from .log_scrub import scrub_shared

    out = scrub_shared("\n".join(lines[-entries:]))
    return out if len(out) <= limit else "…" + out[-limit:]


def _note_with(existing: Any, line: str) -> str:
    existing = trim(to_str(existing or ""))
    if line in existing:
        return existing
    return line if existing == "" else existing + "\n\n" + line


CI_FAILED_AFTER_REVIEW_NOTE = ("CI failed on the pull request during a review that did not finish. Fix the failures "
                               "on the same branch and pull request (see its checks), then report done again.")


def _place_returned_todo(db: Connection, key: str) -> None:
    from .tickets import place_todo_ticket

    place_todo_ticket(db, key)


def _ci_failed_at(db: Connection, ticket: dict, head_sha: str) -> bool:
    """CI is known to have failed on this commit (stored by the CI gate while a reviewer held the ticket)."""
    current = fetch_one(db, "SELECT ci_state, head_sha FROM tickets WHERE id = :id", {"id": int(ticket["id"])}) or {}
    return to_str(current.get("ci_state")) == "failed" and head_sha in to_str(current.get("head_sha") or "").split(",")


def _free_review(db: Connection, run: dict, now: datetime) -> str:
    """Clear a review that ended without a result. With CI green another reviewer takes it; with CI red (a review
    fix that failed and was never fixed) nobody would, so it goes back to to-do like any CI failure."""
    ticket = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k AND review_run_id = :r",
                       {"k": run["ticket_key"], "r": run["id"]})
    if ticket is None:
        return "review freed"
    if to_str(ticket.get("status")) == "in_review" and to_str(ticket.get("ci_state")) == "failed":
        boost = to_int(ticket.get("claim_boost") or 0) or int(time.time())
        db.execute(f"""UPDATE tickets SET status = 'todo', help_note = :note, claim_boost = :boost, queue_order = NULL,
                       {CLEAR_REVIEWER}, {CLEAR_APPROVAL}, updated_at = :now WHERE id = :id""",
                   {"note": _note_with(ticket.get("help_note"), CI_FAILED_AFTER_REVIEW_NOTE), "boost": boost,
                    "now": _stamp(now), "id": int(ticket["id"])})
        _place_returned_todo(db, str(ticket["ticket_key"]))
        log_event(db, int(ticket["project_id"]), str(ticket["ticket_key"]), None, "ci_failed", {"after": "review"})
        return "to-do (CI failed)"
    db.execute(f"UPDATE tickets SET {CLEAR_REVIEWER} WHERE id = :id", {"id": int(ticket["id"])})
    return "review freed"


def _put_back(db: Connection, run: dict, now: datetime, note: str, user: dict | None) -> str:
    """Return a run's work to the queue (release). Returns what happened."""
    kind = to_str(run["kind"])
    if kind == "implement":
        ticket = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k AND status = 'in_progress' AND claim_run_id = :r",
                           {"k": run["ticket_key"], "r": run["id"]})
        if ticket is None:
            return "gone"
        db.execute(f"""UPDATE tickets SET status = 'todo', help_note = :note, {CLEAR_CLAIM}, updated_at = :now
                       WHERE id = :id AND status = 'in_progress'""",
                   {"note": _note_with(ticket.get("help_note"), note), "now": _stamp(now), "id": int(ticket["id"])})
        _place_returned_todo(db, str(ticket["ticket_key"]))
        return "todo"
    if kind == "review":
        return _free_review(db, run, now)
    if kind == "merge":
        db.execute("UPDATE tickets SET merge_run_id = '', merge_lease_expires_at = '' WHERE ticket_key = :k AND merge_run_id = :r",
                   {"k": run["ticket_key"], "r": run["id"]})
        return "merge freed"
    db.execute("""UPDATE drafts SET status = 'queued', pid = 0, started_at = '', updated_at = :now
                  WHERE id = :id AND status = 'running'""", {"now": _stamp(now), "id": to_int(run["draft_id"])})
    return "draft queued"


# --- lease expiry --------------------------------------------------------------------------------------------------

def expire_leases(db: Connection, now: datetime | None = None) -> str:
    """Put back the work of every open run whose lease has passed (the worker tick, and every next_job).
    - implement: back to to-do with a "continue" note, counted like a silent agent: after AGENT_QUIET_RETRIES
      returns the ticket is blocked (need_help) instead;
    - review: the reviewer is cleared;
    - merge: the merge is free for the next member;
    - draft: queued again.
    The run is closed as expired; its usage stays as the last heartbeat left it."""
    from .runner import agent_quiet_retries

    now = _utc(now)
    stamp = _stamp(now)
    notes: list[str] = []
    expired = "SELECT * FROM job_runs WHERE ended_at = '' AND lease_expires_at <> '' AND lease_expires_at < :now ORDER BY seq"
    with transaction(db):
        runs = fetch_all(db, expired, {"now": stamp})
        if runs:
            # The projects' handout locks, then read again: a run reported or expired meanwhile is gone.
            lock_project(db, *[r["project_id"] for r in runs])
            runs = fetch_all(db, expired, {"now": stamp})
        for run in runs:
            kind = to_str(run["kind"])
            minutes = max(1, run_lease_seconds(run) // 60)
            login = _login(db, run["user_id"])
            if kind == "implement":
                ticket = fetch_one(db, """SELECT * FROM tickets WHERE ticket_key = :k AND status = 'in_progress'
                                          AND claim_run_id = :r""", {"k": run["ticket_key"], "r": run["id"]})
                if ticket is not None:
                    returns = to_int(ticket.get("quiet_returns") or 0)
                    if returns >= agent_quiet_retries():
                        where = " on ".join(x for x in (login, to_str(run.get("machine") or "")) if x) or "an agent"
                        beat = to_str(run.get("last_heartbeat") or "")
                        note = (f"The job lease expired {returns + 1} times: no heartbeat from the agent for {minutes} minutes. "
                                f"Last run: {where} ({to_str(run.get('agent') or 'agent')}), "
                                + (f"last heartbeat {beat}. " if beat else "no heartbeat at all. ")
                                + "trun was stopped, the machine slept or went offline, or the agent hung. "
                                "It needs a person to look: open the ticket's Log.")
                        tail = last_agent_output(to_str(run["ticket_key"]))
                        if tail:
                            note += "\n\nThe agent's last output:\n" + tail
                        from .need_help import notify_need_help, server_help

                        steps, reply = server_help("lease")
                        db.execute(f"""UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps,
                                       help_reply = :reply, blocked_from = 'in_progress',
                                       {CLEAR_CLAIM}, queue_order = NULL, updated_at = :now
                                       WHERE id = :id AND status = 'in_progress'""",
                                   {"note": _note_with(ticket.get("help_note"), note), "steps": steps, "reply": reply,
                                    "now": stamp, "id": int(ticket["id"])})
                        notify_need_help(db, str(ticket["ticket_key"]))
                        notes.append(str(ticket["ticket_key"]) + " need_help (lease)")
                    else:
                        note = (f"The job lease of {login or 'an agent'} expired: no heartbeat for {minutes} minutes. "
                                "Continue the existing branch and pull request. Do not start the ticket over.")
                        db.execute(f"""UPDATE tickets SET status = 'todo', help_note = :note, {CLEAR_CLAIM},
                                       quiet_returns = COALESCE(quiet_returns, 0) + 1, updated_at = :now
                                       WHERE id = :id AND status = 'in_progress'""",
                                   {"note": _note_with(ticket.get("help_note"), note), "now": stamp, "id": int(ticket["id"])})
                        _place_returned_todo(db, str(ticket["ticket_key"]))
                        notes.append(str(ticket["ticket_key"]) + " to-do (lease)")
            elif kind == "review":
                notes.append(str(run["ticket_key"]) + " " + _free_review(db, run, now) + " (lease)")
            elif kind == "merge":
                db.execute("UPDATE tickets SET merge_run_id = '', merge_lease_expires_at = '' WHERE ticket_key = :k AND merge_run_id = :r",
                           {"k": run["ticket_key"], "r": run["id"]})
                notes.append(str(run["ticket_key"]) + " merge freed (lease)")
            else:
                db.execute("""UPDATE drafts SET status = 'queued', pid = 0, started_at = '', updated_at = :now
                              WHERE id = :id AND status = 'running'""", {"now": stamp, "id": to_int(run["draft_id"])})
                notes.append("draft " + str(to_int(run["draft_id"])) + " queued (lease)")
            _close_run(db, str(run["id"]), "expired", now)
            log_event(db, int(run["project_id"]), to_str(run["ticket_key"]), None, "job_expired",
                      {"kind": kind, "run_id": str(run["id"]), "user": login})
    return ", ".join(notes)


# --- the GitHub App ------------------------------------------------------------------------------------------------

class _App:
    """The App client a report checks with: the one given (tests), else one from the environment."""

    def __init__(self, lookup: Any) -> None:
        from .github_app import app_client

        self.owned = lookup is None
        self.client = app_client() if lookup is None else lookup
        if self.client is None:
            raise ValueError("The GitHub App is not configured on this server, so the report cannot be checked.")

    def __enter__(self) -> Any:
        return self.client

    def __exit__(self, *exc: Any) -> None:
        if self.owned:
            self.client.close()


def _parse_pr_url(url: str) -> tuple[str, int] | None:
    m = _PR_URL.fullmatch(trim(url))
    return (m.group(1), int(m.group(2))) if m else None


def _pr_state_word(pr: dict) -> str:
    if pr.get("merged") or pr.get("merged_at"):
        return "MERGED"
    return "OPEN" if str(pr.get("state") or "") == "open" else "CLOSED"


def added_conflict_markers(files: list[dict]) -> list[str]:
    """file:line of conflict markers in the lines a pull request adds (from the patches)."""
    found: list[str] = []
    for f in files:
        patch = f.get("patch")
        if not isinstance(patch, str):
            continue
        new_line = 0
        for line in patch.split("\n"):
            hunk = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if hunk:
                new_line = int(hunk.group(1))
                continue
            if line.startswith("+") and not line.startswith("+++"):
                if _CONFLICT.match(line[1:]):
                    found.append(str(f.get("filename") or "") + ":" + str(new_line))
                new_line += 1
            elif not line.startswith("-"):
                new_line += 1
    return found


def _project_repo(project: dict) -> tuple[str, str, str, int]:
    from .github_app import split_repo

    repo = str(project.get("github_repo") or "")
    owner, name = split_repo(repo)
    return repo, owner, name, to_int(project.get("installation_id") or 0)


def knowledge_update_problems(changed: list[str] | None, bodies: list[str], config: dict) -> list[str]:
    """Done needs a knowledge file change, or a ## Knowledge section that says why nothing changed."""
    from .project_config import knowledge_target
    from .prverify import declared_section_problems

    target = knowledge_target(config)
    if target == "":
        return []
    files = changed or []
    if target.lower().endswith(".md"):
        touched = target in files
        where = target
    else:
        folder = target if target.endswith("/") else target + "/"
        touched = any(p == folder.rstrip("/") or p.startswith(folder) for p in files)
        where = folder
    if touched:
        return []
    section = declared_section_problems(["Knowledge"], bodies)
    if not section:
        return []
    return ["The pull request does not change a file under " + where
            + ", and its text has no ## Knowledge section saying in one sentence why nothing needed to change. "
            + "Update the knowledge pages, or add that section, then report again."]


def pull_request_check(client: Any, project: dict, ticket: dict, urls: list[str], test_cmd: str,
                       config: dict) -> tuple[list[str], list[dict]]:
    """The server's checks of a finished ticket, read through the App: ([problems], [pull request objects]).

    - each URL is an open pull request of the project's repository whose head branch is the ticket key;
    - the body has `## Testing` with the exact test command, `## Acceptance criteria` and `## Requirements`
      when the ticket has them, and the config's pull_request.required_sections;
    - pull_request.skill_must_change is among the changed files;
    - a file under knowledge changed, or the body has a ## Knowledge section with a reason;
    - no paths that differ only by case, and no conflict markers in the added lines."""
    from .github_app import GitHubAppError
    from .prverify import case_clash_problems, declared_section_problems, pull_request_problems
    from .workitems import project_skill_problems, ticket_acceptance_ids, ticket_requirement_ids

    repo, owner, name, inst = _project_repo(project)
    key = str(ticket["ticket_key"])
    problems: list[str] = []
    prs: list[dict] = []
    records: dict[str, dict] = {}
    changed: list[str] = []
    paths: list[str] = []
    markers: list[str] = []
    for url in urls:
        parsed = _parse_pr_url(url)
        if parsed is None or parsed[0].lower() != repo.lower():
            problems.append(url + " is not a pull request of " + repo + ".")
            continue
        try:
            pr = client.pull_request(inst, owner, name, parsed[1])
            if pr is None:
                problems.append(url + " was not found on GitHub.")
                continue
            files = client.pull_request_files(inst, owner, name, parsed[1])
        except GitHubAppError as e:
            problems.append(url + " could not be read through the GitHub App: " + str(e))
            continue
        state = _pr_state_word(pr)
        if state != "OPEN":
            problems.append(url + " is " + ("already merged" if state == "MERGED" else "closed") + "; done needs an open pull request.")
        head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        if str(head.get("ref") or "") != key:
            problems.append(url + " is from branch " + (str(head.get("ref") or "") or "?") + "; the branch must be " + key + ".")
        from .projects import merge_to_base_allowed, project_human_interview, project_testing_branch, pull_request_base_branch

        base = pr.get("base") if isinstance(pr.get("base"), dict) else {}
        base_ref = str(base.get("ref") or "")
        wanted = pull_request_base_branch(project)
        if base_ref != wanted:
            problems.append(url + " targets branch " + (base_ref or "?") + "; it must target " + wanted + ".")
        if project_human_interview(project) and project_testing_branch(project) == "":
            problems.append("This project allows human interview but has no testing branch configured.")
        elif not merge_to_base_allowed(project, base_ref):
            main = str(project.get("base_branch") or "main")
            problems.append(url + " targets " + main + " directly; merge to the testing branch ("
                            + project_testing_branch(project) + ") first.")
        records[url] = {"state": "OPEN" if state == "OPEN" else "CLOSED", "body": str(pr.get("body") or "")}
        prs.append(pr)
        for f in files:
            filename = str(f.get("filename") or "")
            changed.append(filename)
            if str(f.get("status") or "") != "removed":
                paths.append(filename)
        markers += added_conflict_markers(files)
    if problems:
        return problems, prs
    problems = pull_request_problems(urls, test_cmd, lambda u: records.get(trim(u)), ticket_acceptance_ids(ticket),
                                     ticket_requirement_ids(ticket))
    pr_config = config.get("pull_request") if isinstance(config.get("pull_request"), dict) else {}
    bodies = [r["body"] for r in records.values()]
    if not problems:
        problems = declared_section_problems([str(s) for s in pr_config.get("required_sections") or []], bodies)
        problems = [p.replace("The project skill requires", "ticket-runner.yml requires") for p in problems]
    if not problems:
        problems = project_skill_problems(changed, str(pr_config.get("skill_must_change") or ""))
        problems = [p.replace("The branch does not update", "The pull request does not change") for p in problems]
    if not problems:
        problems = knowledge_update_problems(changed, bodies, config)
    if not problems:
        problems = case_clash_problems(paths)
    if not problems and markers:
        problems = ["The pull request adds merge conflict markers: " + "; ".join(markers[:10])
                    + ". Resolve them (keep both sides where both are right), commit, push, and report again."]
    return problems, prs


# --- reports -------------------------------------------------------------------------------------------------------

def _run_ticket(db: Connection, run: dict, status: str, column: str) -> dict:
    """The run's ticket, locked: the project's handout lock first (always before any row lock), then the row."""
    if db.in_transaction:
        lock_project(db, int(run["project_id"]))
    ticket = fetch_one(db, f"SELECT * FROM tickets WHERE ticket_key = :k AND status = :s AND {column} = :r FOR UPDATE",
                       {"k": run["ticket_key"], "s": status, "r": run["id"]})
    if ticket is None:
        raise JobEnded("This job is no longer yours: the ticket moved on. Ask for the next job.")
    return ticket


def _project_of(db: Connection, run: dict) -> dict:
    project = fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": int(run["project_id"])})
    if project is None:
        raise JobEnded("The project was deleted.")
    return project


def _require_kind(run: dict, kind: str) -> None:
    if run["kind"] != kind:
        raise ValueError("This is a " + str(run["kind"]) + " job, not a " + kind + " job.")


def report_done(db: Connection, user: dict, run_id: str, pr_urls: Any, test_cmd: str, test_output: str = "",
                usage: Any = None, lookup: Any = None, now: datetime | None = None) -> dict:
    """The agent says its pull request is ready. The server checks it through the App; any problem raises
    ValueError and the ticket stays in progress with its lease. On success the ticket is in review, waiting
    for CI, with this user as its author."""
    from .evidence import test_command_problems
    from .github_sync import pr_state_row, refresh_checks, upsert_pr
    from .github_app import GitHubAppError

    now = _utc(now)
    cleaned = clean_usage(usage)
    run = _own_run(db, user, run_id)
    _require_kind(run, "implement")
    ticket = _run_ticket(db, run, "in_progress", "claim_run_id")
    project = _project_of(db, run)
    config = project_config(project)
    test_cmd = trim(to_str(test_cmd))
    urls = [u for u in (trim(to_str(u)) for u in (pr_urls if isinstance(pr_urls, list) else [pr_urls])) if u != ""]
    problems = test_command_problems(test_cmd)
    if not urls:
        problems.append("done requires a pull request URL.")
    prs: list[dict] = []
    if not problems:
        with _App(lookup) as client:
            problems, prs = pull_request_check(client, project, ticket, urls, test_cmd, config)
            if not problems:
                with transaction(db):
                    lock_project(db, int(run["project_id"]))
                    _store_usage(db, run_id, cleaned)
                    head_sha = ",".join(str((p.get("head") or {}).get("sha") or "") for p in prs)
                    from .log_scrub import scrub_shared

                    output = scrub_shared(to_str(test_output))
                    raw = output.encode("utf-8")
                    if len(raw) > TEST_OUTPUT_MAX_BYTES:
                        output = "[truncated]\n" + raw[-TEST_OUTPUT_MAX_BYTES:].decode("utf-8", "ignore")
                    evidence = EVIDENCE_LABEL + "\nCommand: " + test_cmd + "\nOutput:\n" + output
                    from .tickets import ticket_wants_human_approval

                    next_status = "human_approval" if ticket_wants_human_approval(db, ticket) else "in_review"
                    cur = db.execute(
                        f"""UPDATE tickets SET status = :st, ci_state = 'pending', ci_since = :now,
                               author_user_id = :u, pr_urls = :prs, head_sha = :sha, evidence = :evidence, help_note = '',
                               help_steps = '', help_reply = '',
                               claim_boost = 0, queue_order = NULL, review_epoch = :now, quiet_returns = 0,
                               help_attempts = 0, merge_failures = 0, {CLEAR_CLAIM}, {CLEAR_REVIEWER}, {CLEAR_APPROVAL}, updated_at = :now
                            WHERE id = :id AND status = 'in_progress' AND claim_run_id = :run""",
                        {"now": _stamp(now), "st": next_status, "u": int(user["id"]), "prs": "\n".join(urls), "sha": head_sha,
                         "evidence": evidence, "id": int(ticket["id"]), "run": run_id},
                    )
                    if cur.rowcount != 1:
                        raise JobEnded("This job is no longer yours: the ticket moved on.")
                    _close_run(db, run_id, "done", now)
                    log_event(db, int(project["id"]), str(ticket["ticket_key"]), user, "job_done",
                              {"run_id": run_id, "pr_urls": urls, "test_cmd": test_cmd, "status": next_status})
                    repo, _, _, _ = _project_repo(project)
                    for pr in prs:
                        upsert_pr(db, repo, pr)
                # The checks may have finished before the pull request was known: read them now.
                repo, _, _, inst = _project_repo(project)
                for pr in prs:
                    try:
                        refresh_checks(db, client, repo, int(pr["number"]), str((pr.get("head") or {}).get("sha") or ""), inst)
                    except (GitHubAppError, KeyError, TypeError, ValueError):
                        pass
    if problems:
        if cleaned:
            _store_usage(db, run_id, cleaned)
        raise ValueError("Not reported. " + " ".join(problems) + " Fix the pull request, or report need_help.")
    repo = str(project["github_repo"])
    for pr in prs:
        row = pr_state_row(db, repo, int(pr["number"]))
        if row is not None:
            on_pr_state_changed(db, row, now)
    stored = to_str(fetch_value(db, "SELECT status FROM tickets WHERE ticket_key = :k", {"k": str(ticket["ticket_key"])}))
    if stored == "human_approval":
        from .email import notify_human_approval

        notify_human_approval(db, int(project["id"]), str(ticket["ticket_key"]), str(ticket.get("summary") or ""))
    notice = str(ticket["ticket_key"]) + (" waits for human approval." if stored == "human_approval"
                                          else " is in review, waiting for CI.")
    return {"run_id": run_id, "key": str(ticket["ticket_key"]), "status": stored,
            "ci_state": _ci_state(db, str(ticket["ticket_key"])), "notice": notice}


def _ci_state(db: Connection, key: str) -> str:
    return to_str(fetch_value(db, "SELECT ci_state FROM tickets WHERE ticket_key = :k", {"k": key}) or "")


def report_need_help(db: Connection, user: dict, run_id: str, note: str, usage: Any = None,
                     now: datetime | None = None, *, steps: str = "", reply: str = "",
                     needs_person: bool = False) -> dict:
    """The agent is stuck. An implementation or a review goes back for another agent to try, with the note (the
    branch and pull request stay); after agent_help_attempts() agents in a row got stuck, the ticket needs a
    person instead. needs_person blocks on this attempt. A draft fails with the note."""
    from .need_help import as_flag, clean_reply, clean_steps, notify_need_help
    from .runner import agent_help_attempts

    now = _utc(now)
    cleaned = clean_usage(usage)
    from .log_scrub import scrub_shared

    note = scrub_shared(trim(to_str(note)))
    if note == "":
        raise ValueError("need_help requires a note.")
    if len(note) > 4000:
        raise ValueError("The note must be 4000 characters or fewer.")
    steps = clean_steps(steps)
    reply = clean_reply(reply)
    needs_person = as_flag(needs_person)
    blocked_key = ""
    with transaction(db):
        run = _own_run(db, user, run_id)
        _store_usage(db, run_id, cleaned)
        kind = to_str(run["kind"])
        key = to_str(run["ticket_key"])
        login = to_str(user.get("login") or "") or "an agent"
        outcome = "need_help"
        if kind in ("implement", "review"):
            ticket = _run_ticket(db, run, "in_progress" if kind == "implement" else "in_review",
                                 "claim_run_id" if kind == "implement" else "review_run_id")
            limit = agent_help_attempts()
            attempt = to_int(ticket.get("help_attempts") or 0) + 1
            what = "Implementation" if kind == "implement" else "Review"
            line = f"{what} stuck, attempt {attempt} of {limit} ({login}): {note}"
            clear = CLEAR_CLAIM if kind == "implement" else CLEAR_REVIEWER
            stored_steps = steps if steps != "" else to_str(ticket.get("help_steps") or "")
            stored_reply = reply if reply != "" else to_str(ticket.get("help_reply") or "")
            if attempt < limit and not needs_person:
                # Another agent tries first: it reads this note and works around the problem if it can.
                back = "todo" if kind == "implement" else "in_review"
                db.execute(f"""UPDATE tickets SET status = :back, help_note = :note, help_steps = :steps,
                               help_reply = :reply, help_attempts = :n, {clear},
                               updated_at = :now WHERE id = :id""",
                           {"back": back, "note": _note_with(ticket.get("help_note"), line), "n": attempt,
                            "steps": stored_steps, "reply": stored_reply,
                            "now": _stamp(now), "id": int(ticket["id"])})
                if back == "todo":
                    _place_returned_todo(db, key)
                outcome = "stuck"
            else:
                if needs_person:
                    line += ("\n\nOnly a person can do the next step. One of the project's "
                             f"owners, or {login}, adds the details that are missing and moves it to to do.")
                else:
                    tried = f"{limit} agents in a row could not" if limit > 1 else "The agent could not"
                    line += (f"\n\n{tried} get past this. It needs a person: one of the project's "
                             f"owners, or {login}, adds the details that are missing and moves it to to do.")
                blocked = "in_progress" if kind == "implement" else "in_review"
                db.execute(f"""UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps,
                               help_reply = :reply, help_attempts = 0,
                               blocked_from = :blocked, {clear}, queue_order = NULL, updated_at = :now WHERE id = :id""",
                           {"note": _note_with(ticket.get("help_note"), line), "blocked": blocked,
                            "steps": stored_steps, "reply": stored_reply,
                            "now": _stamp(now), "id": int(ticket["id"])})
                blocked_key = key
        else:
            cur = db.execute("""UPDATE drafts SET status = 'failed', pid = 0, error = :e, updated_at = :now
                                WHERE id = :id AND status = 'running'""",
                             {"e": note, "now": _stamp(now), "id": to_int(run["draft_id"])})
            if cur.rowcount != 1:
                raise JobEnded("This draft is no longer running.")
        _close_run(db, run_id, "need_help", now, note)
        log_event(db, int(run["project_id"]), key, user, "job_need_help",
                  {"kind": kind, "run_id": run_id, "note": note, "blocked": outcome == "need_help"})
    if blocked_key:
        notify_need_help(db, blocked_key)
    if outcome == "stuck":
        return {"run_id": run_id, "notice": "Reported need help. Another agent tries it next, with your note."}
    return {"run_id": run_id, "notice": "Reported need help. The ticket needs a person."}


def _latest_reviews(reviews: list[dict]) -> dict[str, dict]:
    """login (lower case) -> that reviewer's latest decisive review (APPROVED / CHANGES_REQUESTED / DISMISSED),
    else their latest COMMENTED one."""
    out: dict[str, dict] = {}
    for review in reviews:
        user = review.get("user") if isinstance(review.get("user"), dict) else {}
        login = str(user.get("login") or "").lower()
        state = str(review.get("state") or "").upper()
        if login == "" or state in ("", "PENDING"):
            continue
        prev = out.get(login)
        if state == "COMMENTED" and prev is not None and prev.get("state") in ("APPROVED", "CHANGES_REQUESTED"):
            continue
        out[login] = {**review, "state": state}
    return out


def _app_comments(client: Any, inst: int, owner: str, name: str, number: int, reviews: list[dict],
                  members: set[str] | None = None, extra_logins: set[str] | None = None) -> list[dict]:
    from .github_app import GitHubAppError
    from .github_sync import comment_from_github
    from .review import comment_author_may_write

    rows = [c for c in (comment_from_github(r, "review") for r in reviews) if c]
    try:
        rows += [c for c in (comment_from_github(r, "inline") for r in
                             client.pull_request_review_comments(inst, owner, name, number)) if c]
        rows += [c for c in (comment_from_github(r, "comment") for r in client.issue_comments(inst, owner, name, number)) if c]
    except GitHubAppError:
        pass
    extra = {x.lower() for x in (extra_logins or set()) if x}
    return [c for c in rows if comment_author_may_write(c, members)
            or str(c.get("author") or "").lower() in extra]


def report_review(db: Connection, user: dict, run_id: str, outcome: str, merged: bool = False, note: str = "",
                  usage: Any = None, lookup: Any = None, now: datetime | None = None) -> dict:
    """The reviewer's result, verified through the App before anything changes:
    - merged: the pull request is merged -> done;
    - approved (not merged): this user's GitHub account approved it (in a single-member project, reviewed or
      commented on it during this job) -> stays in review, approved at the pull request's head commit; a merge
      job (any member's trun) merges it once CI passed and it is mergeable. It is not reviewed again unless a
      new commit voids the approval;
    - changes_requested: this user's account requested changes (single member: commented during this job) ->
      back to to-do ahead of the queue with the comments stored, the original author's agent first."""
    from .github_app import GitHubAppError
    from .github_sync import upsert_pr
    from .members import approved_logins
    from .review import merge_pr_comments, pr_comments_list, review_comments_json, review_time_unix

    now = _utc(now)
    cleaned = clean_usage(usage)
    outcome = to_str(outcome)
    if outcome not in REVIEW_OUTCOMES:
        raise ValueError("outcome must be approved, changes_requested or commented_approve.")
    if merged and outcome == "changes_requested":
        raise ValueError("A pull request with changes requested is not merged.")
    run = _own_run(db, user, run_id, open_only=False)
    _require_kind(run, "review")
    if to_str(run["ended_at"]) != "" and to_str(run["outcome"]) == "merged" and merged:
        # The merge webhook got here first and already marked the ticket done.
        _store_usage(db, run_id, cleaned)
        key = to_str(run["ticket_key"])
        return {"run_id": run_id, "key": key, "status": "done", "notice": key + ": merged."}
    if to_str(run["ended_at"]) != "":
        raise JobEnded("This job has ended (" + (to_str(run["outcome"]) or "closed") + "). Ask for the next job.")
    ticket = _run_ticket(db, run, "in_review", "review_run_id")
    project = _project_of(db, run)
    from .github_app import app_bot_login

    bot = app_bot_login().lower()
    used_app = to_int(run.get("github_token_app") or 0) == 1
    from .repo_access import app_may_write

    solo = (single_member(db, int(project["id"])) or to_int(ticket.get("author_user_id") or 0) == int(user["id"])
            or used_app or app_may_write(project))
    if outcome == "commented_approve" and not solo:
        raise ValueError("commented_approve is only for reviewing your own pull request, or when GitHub "
                         "does not let this account approve. Approve the pull request on GitHub.")
    login = to_str(user.get("login") or "").lower()
    reviewers = {login}
    if used_app and bot:
        reviewers.add(bot)
    repo, owner, name, inst = _project_repo(project)
    started = _unix(to_str(run["started_at"])) or 0
    from .review import ticket_pr_list

    urls = ticket_pr_list(to_str(ticket.get("pr_urls") or ""))
    if not urls:
        raise ValueError("The ticket has no pull request.")
    problems: list[str] = []
    live_comments: list[dict] = []
    prs: list[dict] = []
    with _App(lookup) as client:
        for url in urls:
            parsed = _parse_pr_url(url)
            if parsed is None or parsed[0].lower() != repo.lower():
                problems.append(url + " is not a pull request of " + repo + ".")
                continue
            try:
                pr = client.pull_request(inst, owner, name, parsed[1])
                reviews = client.pull_request_reviews(inst, owner, name, parsed[1]) if pr is not None else []
            except GitHubAppError as e:
                problems.append(url + " could not be read through the GitHub App: " + str(e))
                continue
            if pr is None:
                problems.append(url + " was not found on GitHub.")
                continue
            prs.append(pr)
            comments = _app_comments(client, inst, owner, name, parsed[1], reviews,
                                     approved_logins(db, int(project["id"])),
                                     extra_logins=reviewers if used_app else None)
            live_comments += comments
            latest = _latest_reviews(reviews)
            mine = latest.get(login)
            if used_app and bot and (mine is None or mine.get("state") not in ("APPROVED", "CHANGES_REQUESTED")):
                bot_review = latest.get(bot)
                if bot_review is not None:
                    mine = bot_review
            head_sha = str((pr.get("head") or {}).get("sha") or "")
            during = [c for c in comments if str(c.get("author") or "").lower() in reviewers
                      and review_time_unix(to_str(c.get("created_at"))) >= started - 120]
            who = login + (" or " + bot if used_app and bot else "")
            if merged:
                if _pr_state_word(pr) != "MERGED":
                    problems.append(url + " is not merged on GitHub.")
            elif outcome == "approved":
                if mine is None or mine["state"] != "APPROVED" or (mine.get("commit_id") and head_sha and mine.get("commit_id") != head_sha):
                    problems.append(url + " has no approving review by " + who + " on its latest commit.")
            elif outcome == "commented_approve":
                if not during:
                    problems.append(url + " has no review or comment by " + who + " since this job started.")
            else:
                if solo:
                    if not during:
                        problems.append(url + " has no review or comment by " + who + " since this job started.")
                elif mine is None or mine["state"] != "CHANGES_REQUESTED":
                    problems.append(url + " has no changes-requested review by " + who + ".")
            if not merged and outcome != "changes_requested" and head_sha and _ci_failed_at(db, ticket, head_sha):
                problems.append(url + " has failing CI on its latest commit. Fix it and push, wait for CI "
                                "(`gh pr checks --watch`), or report need-help.")
    if problems:
        if cleaned:
            _store_usage(db, run_id, cleaned)
        raise ValueError("Not reported. " + " ".join(problems))
    from .log_scrub import scrub_shared

    note = scrub_shared(trim(to_str(note)))[:4000]
    stamp = _stamp(now)
    marked_done = False
    key = ""
    with transaction(db):
        ticket = _run_ticket(db, run, "in_review", "review_run_id")
        _store_usage(db, run_id, cleaned)
        for pr in prs:
            upsert_pr(db, repo, pr)
        key = str(ticket["ticket_key"])
        if merged:
            marked_done = _mark_done(db, ticket, now)
            result, status = "merged", "done"
        elif outcome in ("approved", "commented_approve"):
            # The review's own comments are not feedback: the epoch moves past them.
            sha = ",".join(str((p.get("head") or {}).get("sha") or "") for p in prs)
            db.execute(f"""UPDATE tickets SET review_epoch = :now, {CLEAR_REVIEWER}, approved_by_user_id = :u,
                           approved_head_sha = :sha, approved_at = :now, merge_run_id = '', merge_lease_expires_at = '',
                           merge_failures = 0, {CLEAR_OWNER_WAIT}, updated_at = :now WHERE id = :id""",
                       {"now": stamp, "u": int(user["id"]), "sha": sha, "id": int(ticket["id"])})
            result, status = "approved", "in_review"
        else:
            members = approved_logins(db, int(project["id"]))
            comments = merge_pr_comments(pr_comments_list(to_str(ticket.get("pr_comments") or ""), members),
                                         live_comments, members)
            if note:
                comments.append({"id": "note:" + run_id, "author": login, "body": note, "created_at": stamp,
                                 "url": "", "kind": "comment", "state": ""})
            boost = to_int(ticket.get("claim_boost") or 0) or int(time.time())
            db.execute(f"""UPDATE tickets SET status = 'todo', pr_comments = :c, claim_boost = :boost, queue_order = NULL,
                           review_rounds = COALESCE(review_rounds, 0) + 1, ci_state = '', {CLEAR_REVIEWER}, {CLEAR_OWNER_WAIT},
                           updated_at = :now WHERE id = :id""",
                       {"c": review_comments_json(comments, members), "boost": boost, "now": stamp, "id": int(ticket["id"])})
            _place_returned_todo(db, key)
            result, status = "changes_requested", "todo"
        _close_run(db, run_id, result, now, note)
        log_event(db, int(project["id"]), key, user, "review_" + result, {"run_id": run_id, "note": note})
    if marked_done:
        from .email import notify_ticket_done_row

        notify_ticket_done_row(db, ticket)
    if result == "approved":
        _refresh_review_gates(db, project, urls, lookup)
        current = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key})
        if current is not None:
            sync_owner_wait(db, current, now)
            current = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key}) or current
            if to_str(current.get("owner_wait_note") or "") != "":
                notice = key + ": approved. " + to_str(current["owner_wait_note"])
                return {"run_id": run_id, "key": key, "status": status, "notice": notice}
    notice = key + ": " + result.replace("_", " ") + "."
    if result == "approved":
        notice = key + ": approved. A merge job merges it when CI is green and it is mergeable."
    return {"run_id": run_id, "key": key, "status": status, "notice": notice}


def _refresh_review_gates(db: Connection, project: dict, urls: list[str], lookup: Any) -> None:
    """Read reviewDecision, requested reviewers and files for each pull request. Failures are ignored."""
    from .github_app import GitHubAppError
    from .github_sync import refresh_review_gate

    try:
        repo, _owner, _name, inst = _project_repo(project)
    except ValueError:
        return
    if not inst:
        return
    try:
        with _App(lookup) as client:
            for url in urls:
                parsed = _parse_pr_url(url)
                if parsed is None or parsed[0].lower() != repo.lower():
                    continue
                try:
                    refresh_review_gate(db, client, repo, parsed[1], inst)
                except (GitHubAppError, AttributeError, TypeError, ValueError):
                    pass
    except (ValueError, GitHubAppError):
        pass


def report_merge(db: Connection, user: dict, run_id: str, merged: bool, error: str = "", usage: Any = None,
                 lookup: Any = None, now: datetime | None = None) -> dict:
    """The result of a merge job (`gh pr merge` run by trun, no agent).
    - merged: checked through the App (every pull request of the ticket is merged) -> done;
    - not merged, with the error: the merge is released for the next member. After MERGE_RETRIES failures in a
      row the ticket is blocked for a person with the error, so a merge that cannot work does not loop.
      A conflict is re-read from GitHub whatever the stored mergeable value was; a confirmed conflict sends
      the ticket back to rebase and does not count."""
    from .github_app import GitHubAppError
    from .github_sync import upsert_pr
    from .review import ticket_pr_list

    now = _utc(now)
    cleaned = clean_usage(usage)
    from .log_scrub import scrub_shared

    error = scrub_shared(trim(to_str(error)))[:2000]
    run = _own_run(db, user, run_id, open_only=False)
    _require_kind(run, "merge")
    key = to_str(run["ticket_key"])
    if to_str(run["ended_at"]) != "" and to_str(run["outcome"]) == "merged" and merged:
        _store_usage(db, run_id, cleaned)  # the merge webhook got here first
        return {"run_id": run_id, "key": key, "status": "done", "notice": key + ": merged."}
    if to_str(run["ended_at"]) != "":
        raise JobEnded("This job has ended (" + (to_str(run["outcome"]) or "closed") + "). Ask for the next job.")
    ticket = _run_ticket(db, run, "in_review", "merge_run_id")
    project = _project_of(db, run)
    login = to_str(user.get("login") or "")
    stamp = _stamp(now)
    # A conflict is re-read whatever the stored mergeable value was: it can still be true from before
    # another pull request landed on the base branch. "Still computing" is left out of the failure count
    # only when the merge was claimed while mergeable was unknown.
    if (not merged and not_ready_error(error)
            and (to_int(run.get("mergeable_unknown") or 0) or conflict_error(error))
            and _not_ready_merges(db, key, ticket) < MERGE_NOT_READY_LIMIT):
        return _merge_not_ready(db, user, run, ticket, project, error, cleaned, lookup, now)
    if not merged:
        _refresh_review_gates(db, project, ticket_pr_list(to_str(ticket.get("pr_urls") or "")), lookup)
        current = fetch_one(db, "SELECT * FROM tickets WHERE id = :id", {"id": int(ticket["id"])}) or ticket
        if sync_owner_wait(db, current, now) == "owner_wait":
            with transaction(db):
                ticket = _run_ticket(db, run, "in_review", "merge_run_id")
                _store_usage(db, run_id, cleaned)
                db.execute("""UPDATE tickets SET merge_run_id = '', merge_lease_expires_at = '', updated_at = :now
                              WHERE id = :id""", {"now": stamp, "id": int(ticket["id"])})
                _close_run(db, run_id, "owner_wait", now, error)
                log_event(db, int(project["id"]), key, user, "owner_wait", {"run_id": run_id, "error": error})
            waited = fetch_one(db, "SELECT owner_wait_note FROM tickets WHERE id = :id", {"id": int(ticket["id"])})
            note = to_str((waited or {}).get("owner_wait_note") or "")
            return {"run_id": run_id, "key": key, "status": "in_review",
                    "notice": key + ": " + (note or "waiting for a code owner to approve on GitHub.")}
        with transaction(db):
            ticket = _run_ticket(db, run, "in_review", "merge_run_id")
            _store_usage(db, run_id, cleaned)
            failures = to_int(ticket.get("merge_failures") or 0) + 1
            line = "Merging failed on " + (login or "an agent") + "'s machine: " + (error or "no reason given") + "."
            if failures >= MERGE_RETRIES:
                from .need_help import server_help

                note = line + f" It failed {failures} times in a row; it needs a person to look."
                steps, reply = server_help("merge")
                db.execute(f"""UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps,
                               help_reply = :reply, blocked_from = 'in_review',
                               {CLEAR_APPROVAL}, merge_failures = 0, queue_order = NULL, updated_at = :now WHERE id = :id""",
                           {"note": _note_with(ticket.get("help_note"), note), "steps": steps, "reply": reply,
                            "now": stamp, "id": int(ticket["id"])})
                status = "need_help"
            else:
                db.execute("""UPDATE tickets SET merge_run_id = '', merge_lease_expires_at = '', merge_failures = :f,
                              updated_at = :now WHERE id = :id""", {"f": failures, "now": stamp, "id": int(ticket["id"])})
                status = "in_review"
            _close_run(db, run_id, "merge_failed", now, error)
            log_event(db, int(project["id"]), key, user, "merge_failed", {"run_id": run_id, "error": error})
        if status == "need_help":
            from .need_help import notify_need_help

            notify_need_help(db, key)
        return {"run_id": run_id, "key": key, "status": status,
                "notice": key + (": merging failed; it needs a person." if status == "need_help"
                                 else ": merging failed; another member's trun will try again.")}
    repo, owner, name, inst = _project_repo(project)
    problems: list[str] = []
    prs: list[dict] = []
    with _App(lookup) as client:
        for url in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
            parsed = _parse_pr_url(url)
            if parsed is None or parsed[0].lower() != repo.lower():
                problems.append(url + " is not a pull request of " + repo + ".")
                continue
            try:
                pr = client.pull_request(inst, owner, name, parsed[1])
            except GitHubAppError as e:
                problems.append(url + " could not be read through the GitHub App: " + str(e))
                continue
            if pr is None:
                problems.append(url + " was not found on GitHub.")
            elif _pr_state_word(pr) != "MERGED":
                problems.append(url + " is not merged on GitHub.")
            else:
                prs.append(pr)
    if problems:
        if cleaned:
            _store_usage(db, run_id, cleaned)
        raise ValueError("Not reported. " + " ".join(problems))
    marked_done = False
    with transaction(db):
        ticket = _run_ticket(db, run, "in_review", "merge_run_id")
        _store_usage(db, run_id, cleaned)
        for pr in prs:
            upsert_pr(db, repo, pr)
        marked_done = _mark_done(db, ticket, now)
        _close_run(db, run_id, "merged", now)
        log_event(db, int(project["id"]), key, user, "job_merged", {"run_id": run_id})
    if marked_done:
        from .email import notify_ticket_done_row

        notify_ticket_done_row(db, ticket)
    return {"run_id": run_id, "key": key, "status": "done", "notice": key + ": merged."}


def not_ready_error(error: str) -> bool:
    """True when gh's merge error says GitHub was still computing mergeability, or reported a conflict."""
    return bool(_MERGEABILITY_ERROR.search(error or "")) and "policy" not in (error or "").lower()


def conflict_error(error: str) -> bool:
    """True when gh's merge error says the pull request conflicts with the base branch."""
    return bool(_CONFLICT_ERROR.search(error or "")) and "policy" not in (error or "").lower()


def _not_ready_merges(db: Connection, key: str, ticket: dict) -> int:
    """Merges of this ticket closed as merge_not_ready since its current approval. Past
    MERGE_NOT_READY_LIMIT a not-ready merge counts as a normal failure, so it cannot retry forever."""
    since = to_str(ticket.get("approved_at") or "")
    return to_int(fetch_value(
        db,
        "SELECT COUNT(*) FROM job_runs WHERE ticket_key = :k AND kind = 'merge' AND outcome = 'merge_not_ready'"
        " AND started_at >= :since",
        {"k": key, "since": since},
    ) or 0)


def _merge_not_ready(db: Connection, user: dict, run: dict, ticket: dict, project: dict, error: str,
                     cleaned: dict[str, Any] | None, lookup: Any, now: datetime) -> dict:
    """A merge failed because GitHub had not settled mergeability, or because of a conflict: free the merge
    without counting a failure, then read the pull requests through the App right away. A conflict then sends
    the ticket back to todo (evaluate_ticket); a computed mergeable=true lets the next merge job try again."""
    from .github_app import GitHubAppError
    from .github_sync import refresh_pr
    from .review import ticket_pr_list

    run_id = str(run["id"])
    key = to_str(run["ticket_key"])
    with transaction(db):
        _run_ticket(db, run, "in_review", "merge_run_id")
        _store_usage(db, run_id, cleaned)
        db.execute("UPDATE tickets SET merge_run_id = '', merge_lease_expires_at = '', updated_at = :now WHERE id = :id",
                   {"now": _stamp(now), "id": int(ticket["id"])})
        _close_run(db, run_id, "merge_not_ready", now, error)
        log_event(db, int(project["id"]), key, user, "merge_not_ready", {"run_id": run_id, "error": error})
    refreshed = False
    try:
        repo, _owner, _name, inst = _project_repo(project)
        with _App(lookup) as client:
            for url in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
                parsed = _parse_pr_url(url)
                if parsed is not None and parsed[0].lower() == repo.lower() and inst:
                    refresh_pr(db, client, repo, parsed[1], inst)
                    refreshed = True
    except (ValueError, GitHubAppError):
        pass  # no App here, or GitHub did not answer: the worker's poll refreshes it later
    status = to_str(fetch_value(db, "SELECT status FROM tickets WHERE id = :id", {"id": int(ticket["id"])}) or "")
    notice = key + ": GitHub had not settled whether it can be merged; "
    notice += ("it was read again and " + ("sent back to rebase." if status == "todo" else "will be merged by the next merge job.")
               if refreshed else "it will be read again and retried. This does not count as a failed merge.")
    return {"run_id": run_id, "key": key, "status": status, "notice": notice}


def report_draft(db: Connection, user: dict, run_id: str, answer: Any, usage: Any = None,
                 now: datetime | None = None) -> dict:
    """The draft agent's answer (the JSON object, or its output text). The draft's own checks make it ready
    or failed."""
    from .drafts import finish_draft_output

    now = _utc(now)
    cleaned = clean_usage(usage)
    run = _own_run(db, user, run_id)
    _require_kind(run, "draft")
    draft = fetch_one(db, "SELECT * FROM drafts WHERE id = :id AND status = 'running'", {"id": to_int(run["draft_id"])})
    if draft is None:
        raise JobEnded("This draft is no longer running.")
    output = answer if isinstance(answer, str) else json.dumps(answer)
    with transaction(db):
        lock_project(db, int(run["project_id"]))
        _store_usage(db, run_id, cleaned)
        line = finish_draft_output(db, draft, output)
        status = to_str(fetch_value(db, "SELECT status FROM drafts WHERE id = :id", {"id": int(draft["id"])}))
        _close_run(db, run_id, "draft_" + status, now)
        log_event(db, int(run["project_id"]), "", user, "job_draft", {"run_id": run_id, "draft_id": int(draft["id"]),
                                                                       "status": status})
    error = to_str(fetch_value(db, "SELECT error FROM drafts WHERE id = :id", {"id": int(draft["id"])}) or "")
    return {"run_id": run_id, "draft_id": int(draft["id"]), "status": status, "error": error, "notice": line}


# --- the CI gate ---------------------------------------------------------------------------------------------------

def _mark_done(db: Connection, ticket: dict, now: datetime) -> bool:
    """Merged: the ticket is done. No local worktree to apply: the merge happened on GitHub."""
    from .need_help import CLEAR_HELP_WATCH

    cur = db.execute(f"""UPDATE tickets SET status = 'done', claim_boost = 0, queue_order = NULL, {CLEAR_CLAIM}, {CLEAR_REVIEWER},
                   {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, {CLEAR_HELP_WATCH}, merge_failures = 0, updated_at = :now
                   WHERE id = :id AND status IN ('in_review', 'todo', 'in_progress', 'need_help')""",
                     {"now": _stamp(now), "id": int(ticket["id"])})
    return cur.rowcount == 1


def _close_review_run(db: Connection, ticket: dict, outcome: str, now: datetime) -> None:
    """Close the ticket's open review run and merge run (the work moved on without them)."""
    for column in ("review_run_id", "merge_run_id"):
        run_id = to_str(ticket.get(column) or "")
        if run_id != "":
            _close_run(db, run_id, outcome, now)


def _required_checks(project: dict) -> list[str]:
    pr = project_config(project).get("pull_request")
    return [str(c) for c in (pr.get("required_checks") or [])] if isinstance(pr, dict) else []


def ci_verdict(checks: dict, required: list[str]) -> tuple[str, list[str]]:
    """('passed' | 'failed' | 'pending' | 'none', failed names) for one pull request's checks."""
    runs = checks.get("runs") if isinstance(checks.get("runs"), dict) else {}
    if required:
        considered = {name: runs.get(name, "pending") for name in required}
    else:
        considered = dict(runs)
    if not considered:
        return "none", []
    failed = sorted(n for n, s in considered.items() if s == "failure")
    if failed:
        return "failed", failed
    if all(s == "success" for s in considered.values()):
        return "passed", []
    return "pending", []


def _feedback_after_epoch(ticket: dict, row: dict, ignore: set[str], members: set[str] | None = None) -> list[dict]:
    """Comments that send the ticket back (review_once's rules): a person's comment or changes-requested review
    after the review epoch. The PR author's own comments and the active reviewer's do not count.
    Only people who may write to the repository (or approved project members) count."""
    from .review import comment_author_may_write, review_comment_is_feedback, review_time_unix

    epoch = review_time_unix(to_str(ticket.get("review_epoch") or ""))
    if epoch == 0:
        return []
    out = []
    for c in row.get("comments") or []:
        if str(c.get("author") or "").lower() in ignore:
            continue
        if not comment_author_may_write(c, members):
            continue
        if review_comment_is_feedback(c) and review_time_unix(to_str(c.get("created_at") or "")) > epoch:
            out.append(c)
    for login, review in ((row.get("reviews") or {}).get("by_user") or {}).items():
        if str(login).lower() in ignore or review.get("state") != "CHANGES_REQUESTED":
            continue
        if not comment_author_may_write({"author": login, "author_association": review.get("author_association")}, members):
            continue
        if review_time_unix(to_str(review.get("submitted_at") or "")) > epoch:
            out.append({"id": "review-state:" + str(login), "author": str(login), "body": "Changes requested.",
                        "created_at": str(review.get("submitted_at") or ""), "url": "", "kind": "review",
                        "state": "CHANGES_REQUESTED",
                        "author_association": str(review.get("author_association") or "")})
    return out


def note_ignored_pr_comments(db: Connection, repo: str, number: int, comments: list[dict]) -> None:
    """History for comments that may not instruct an agent. One event per ticket and comment id."""
    from .members import approved_logins
    from .review import comment_author_may_write, review_comment_worth_storing, ticket_pr_list

    url = f"https://github.com/{repo}/pull/{number}".lower()
    projects = fetch_all(db, "SELECT id FROM projects WHERE github_repo <> '' AND lower(github_repo) = lower(:r)",
                         {"r": repo})
    for project in projects:
        pid = int(project["id"])
        members = approved_logins(db, pid)
        tickets = fetch_all(db, "SELECT ticket_key, pr_urls FROM tickets WHERE project_id = :p AND pr_urls <> ''",
                            {"p": pid})
        for ticket in tickets:
            if url not in [u.lower().rstrip("/") for u in ticket_pr_list(to_str(ticket.get("pr_urls") or ""))]:
                continue
            key = str(ticket["ticket_key"])
            seen = set()
            for event in fetch_all(db, "SELECT detail FROM events WHERE ticket_key = :k AND kind = 'ignored_comment'",
                                   {"k": key}):
                try:
                    detail = json.loads(str(event.get("detail") or "{}"))
                except ValueError:
                    detail = {}
                if isinstance(detail, dict) and detail.get("id"):
                    seen.add(str(detail["id"]))
            for comment in comments:
                if not isinstance(comment, dict) or comment.get("bot"):
                    continue
                if not review_comment_worth_storing(comment) and not str(comment.get("body") or "").strip():
                    continue
                if comment_author_may_write(comment, members):
                    continue
                cid = str(comment.get("id") or "")
                login = str(comment.get("author") or "")
                if cid == "" or cid in seen or login == "":
                    continue
                log_event(db, pid, key, None, "ignored_comment", {"login": login, "id": cid})
                seen.add(cid)


def on_pr_state_changed(db: Connection, row: dict, now: datetime | None = None) -> None:
    """The CI gate and the review rules, run after every pr_state change, for each in-review ticket of that
    pull request (and once a tick for the no-CI timeout). A need_help ticket of that pull request becomes done
    when every one of its pull requests is merged, or may show a suggestion when the pull request changed.
    Idempotent: a second call with the same state changes nothing."""
    from .review import ticket_pr_list

    if not row or not row.get("repo"):
        return
    repo, number = str(row["repo"]), int(row.get("number") or 0)
    url = f"https://github.com/{repo}/pull/{number}"
    tickets = fetch_all(db, """SELECT t.* FROM tickets t JOIN projects p ON p.id = t.project_id
                               WHERE t.status IN ('in_review', 'need_help') AND p.github_repo <> ''
                                 AND lower(p.github_repo) = lower(:r)""",
                        {"r": repo})
    for ticket in tickets:
        if url.lower() not in [u.lower().rstrip("/") for u in ticket_pr_list(to_str(ticket.get("pr_urls") or ""))]:
            continue
        evaluate_ticket(db, ticket, now)


def evaluate_ticket(db: Connection, ticket: dict, now: datetime | None = None) -> str:
    """Apply the pull request state to one in-review ticket, or finish a need_help ticket whose pull
    requests are all merged. Returns what happened ('' for nothing)."""
    from .github_sync import pr_state_row
    from .members import approved_logins
    from .review import merge_pr_comments, pr_comments_list, review_comments_json, ticket_pr_list

    now = _utc(now)
    stamp = _stamp(now)
    project = fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": to_int(ticket.get("project_id") or 0)})
    status = to_str(ticket.get("status") or "")
    if project is None or status not in ("in_review", "need_help"):
        return ""
    rows: list[dict] = []
    for url in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
        parsed = _parse_pr_url(url)
        found = pr_state_row(db, parsed[0], parsed[1]) if parsed else None
        if found is None:
            return ""  # not every pull request is known yet
        rows.append(found)
    if not rows:
        return ""
    key = str(ticket["ticket_key"])
    pid = int(project["id"])
    with transaction(db):
        lock_project(db, pid)
        current = fetch_one(db, "SELECT * FROM tickets WHERE id = :id AND status = :s FOR UPDATE",
                            {"id": int(ticket["id"]), "s": status})
        if current is None:
            return ""
        ticket = current
        if all(r.get("merged") for r in rows):
            if _mark_done(db, ticket, now):
                from .email import notify_ticket_done_row

                notify_ticket_done_row(db, ticket)
            _close_review_run(db, ticket, "merged", now)
            log_event(db, pid, key, None, "merged", {"pr": [r["number"] for r in rows]})
            return "done"
        if status == "need_help":
            from .need_help import check_help_ready

            return check_help_ready(db, ticket, now)  # still blocked: suggest if the pull request changed
        if any(str(r.get("state") or "") == "closed" and not r.get("merged") for r in rows):
            from .need_help import notify_need_help, server_help

            steps, reply = server_help("pr_closed")
            db.execute(f"""UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps,
                           help_reply = :reply, blocked_from = 'in_review',
                           {CLEAR_REVIEWER}, {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, queue_order = NULL, claim_boost = 0, updated_at = :now
                           WHERE id = :id""",
                       {"note": _note_with(ticket.get("help_note"), CLOSED_NOTE), "steps": steps, "reply": reply,
                        "now": stamp, "id": int(ticket["id"])})
            _close_review_run(db, ticket, "pr_closed", now)
            log_event(db, pid, key, None, "pr_closed", {})
            notify_need_help(db, key)
            return "need_help"
        # Feedback from a person (or another account) after the review started sends it back.
        ignore = {str(r.get("author_login") or "").lower() for r in rows}
        author = _login(db, ticket.get("author_user_id"))
        if author:
            ignore.add(author.lower())
        reviewer = _login(db, ticket.get("reviewer_user_id"))
        if reviewer:
            ignore.add(reviewer.lower())
        ignore.discard("")
        from .github_app import app_bot_login

        bot = app_bot_login().lower()
        if bot:
            ignore.add(bot)  # the App's bot is never feedback from someone else
        members = approved_logins(db, pid)
        for r in rows:
            note_ignored_pr_comments(db, str(r.get("repo") or ""), int(r.get("number") or 0), r.get("comments") or [])
        feedback = [c for r in rows for c in _feedback_after_epoch(ticket, r, ignore, members)]
        if feedback:
            comments = merge_pr_comments(pr_comments_list(to_str(ticket.get("pr_comments") or ""), members),
                                         [c for r in rows for c in r.get("comments") or []] + feedback, members)
            boost = to_int(ticket.get("claim_boost") or 0) or int(time.time())
            db.execute(f"""UPDATE tickets SET status = 'todo', pr_comments = :c, claim_boost = :boost, queue_order = NULL,
                           ci_state = '', {CLEAR_REVIEWER}, {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, updated_at = :now WHERE id = :id""",
                       {"c": review_comments_json(comments, members), "boost": boost, "now": stamp, "id": int(ticket["id"])})
            _place_returned_todo(db, key)
            _close_review_run(db, ticket, "changes_requested_by_others", now)
            log_event(db, pid, key, None, "changes_requested", {"by": sorted({str(c.get("author")) for c in feedback})})
            return "todo"
        sha = ",".join(str(r.get("head_sha") or "") for r in rows)
        voided = False
        approved = to_str(ticket.get("approved_head_sha") or "")
        if approved != "" and sha != approved:
            # A new commit after the approval: what was approved is not what would be merged. Review it again.
            db.execute(f"""UPDATE tickets SET {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, ci_state = 'pending', ci_since = :now, head_sha = :sha,
                           updated_at = :now WHERE id = :id""", {"now": stamp, "sha": sha, "id": int(ticket["id"])})
            merge_run = to_str(ticket.get("merge_run_id") or "")
            if merge_run != "":
                _close_run(db, merge_run, "approval_void", now)
            log_event(db, pid, key, None, "approval_void", {"approved": approved, "head": sha})
            ticket = {**ticket, "approved_by_user_id": None, "approved_head_sha": "", "approved_at": "", "merge_run_id": "",
                      "merge_lease_expires_at": "", "ci_state": "pending", "ci_since": stamp, "head_sha": sha}
            voided = True
        if any(r.get("mergeable") == 0 for r in rows) and to_str(ticket.get("reviewer_user_id") or "") == "":
            base = str(project.get("base_branch") or "main")
            note = (f"The pull request has conflicts with {base}. Rebase the branch on {base}, resolve them, push, "
                    "and report done again. Keep the same pull request.")
            boost = to_int(ticket.get("claim_boost") or 0) or int(time.time())
            db.execute(f"""UPDATE tickets SET status = 'todo', help_note = :note, claim_boost = :boost, queue_order = NULL,
                           ci_state = '', {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, updated_at = :now WHERE id = :id""",
                       {"note": _note_with(ticket.get("help_note"), note), "boost": boost, "now": stamp, "id": int(ticket["id"])})
            _place_returned_todo(db, key)
            _close_review_run(db, ticket, "not_mergeable", now)
            log_event(db, pid, key, None, "not_mergeable", {})
            return "todo"
        required = _required_checks(project)
        verdicts = [ci_verdict(r.get("checks") or {}, required) for r in rows]
        failed = [(r, names) for r, (state, names) in zip(rows, verdicts) if state == "failed"]
        if failed:
            parts = []
            for r, names in failed:
                urls = ((r.get("checks") or {}).get("urls") or {})
                parts += [n + (" (" + urls[n] + ")" if urls.get(n) else "") for n in names]
            if to_str(ticket.get("reviewer_user_id") or "") != "":
                # A reviewer holds it: usually its own fix is what failed, and fixing it is the reviewer's job.
                # Sending the ticket back would hand it to the author again. Freeing the review sends it back.
                if to_str(ticket.get("ci_state")) == "failed" and to_str(ticket.get("head_sha")) == sha:
                    return ""
                db.execute("UPDATE tickets SET ci_state = 'failed', head_sha = :sha, updated_at = :now WHERE id = :id",
                           {"sha": sha, "now": stamp, "id": int(ticket["id"])})
                log_event(db, pid, key, None, "ci_failed_in_review", {"checks": parts})
                return "ci_failed_in_review"
            note = ("CI failed on the pull request: " + ", ".join(parts)
                    + ". Fix the failures on the same branch and pull request, then report done again.")
            boost = to_int(ticket.get("claim_boost") or 0) or int(time.time())
            db.execute(f"""UPDATE tickets SET status = 'todo', ci_state = 'failed', help_note = :note, claim_boost = :boost,
                           queue_order = NULL, head_sha = :sha, {CLEAR_REVIEWER}, {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, updated_at = :now
                           WHERE id = :id""",
                       {"note": note, "boost": boost, "sha": sha, "now": stamp, "id": int(ticket["id"])})
            _place_returned_todo(db, key)
            _close_review_run(db, ticket, "ci_failed", now)
            log_event(db, pid, key, None, "ci_failed", {"checks": [p for p in parts]})
            return "todo"
        states = {s for s, _ in verdicts}
        if states == {"passed"}:
            if to_str(ticket.get("ci_state")) != "passed" or to_str(ticket.get("head_sha")) != sha:
                db.execute("UPDATE tickets SET ci_state = 'passed', head_sha = :sha, updated_at = :now WHERE id = :id",
                           {"sha": sha, "now": stamp, "id": int(ticket["id"])})
                if to_str(ticket.get("ci_state")) != "passed":
                    log_event(db, pid, key, None, "ci_passed", {})
                waited = sync_owner_wait(db, {**ticket, "ci_state": "passed", "head_sha": sha}, now)
                return waited or "passed"
            waited = sync_owner_wait(db, ticket, now)
            if waited:
                return waited
            return "approval_void" if voided else ""
        if "none" in states and states <= {"none", "passed"}:
            known = to_str(ticket.get("head_sha") or "")
            if known != "" and known != sha:
                # A new commit (often a reviewer's fix) has no checks for its first moments: its CI gets the full
                # wait, not what is left of the previous commit's. Pending, so ci_tick keeps the clock on it.
                db.execute("UPDATE tickets SET ci_state = 'pending', ci_since = :now, head_sha = :sha, updated_at = :now WHERE id = :id",
                           {"sha": sha, "now": stamp, "id": int(ticket["id"])})
                return "pending"
            since = _unix(to_str(ticket.get("ci_since") or "")) or now.timestamp()
            if now.timestamp() - since > ci_none_minutes() * 60:
                from .need_help import notify_need_help, server_help

                steps, reply = server_help("no_ci")
                db.execute(f"""UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps,
                               help_reply = :reply, blocked_from = 'in_review',
                               ci_state = 'none', {CLEAR_REVIEWER}, {CLEAR_APPROVAL}, {CLEAR_OWNER_WAIT}, queue_order = NULL, updated_at = :now
                               WHERE id = :id""",
                           {"note": _note_with(ticket.get("help_note"), NO_CI_NOTE), "steps": steps, "reply": reply,
                            "now": stamp, "id": int(ticket["id"])})
                _close_review_run(db, ticket, "ci_none", now)
                log_event(db, pid, key, None, "ci_none", {})
                notify_need_help(db, key)
                return "need_help"
        # Still running (or a new commit started them again).
        if to_str(ticket.get("ci_state")) != "pending" and to_str(ticket.get("reviewer_user_id") or "") == "":
            db.execute("UPDATE tickets SET ci_state = 'pending', head_sha = :sha, updated_at = :now WHERE id = :id",
                       {"sha": sha, "now": stamp, "id": int(ticket["id"])})
            return "pending"
        if voided:
            sync_owner_wait(db, ticket, now)
            return "approval_void"
        waited = sync_owner_wait(db, ticket, now)
        if waited:
            return waited
    return ""


def owner_wait_note_for(db: Connection, ticket: dict, rows: list[dict], project: dict) -> str:
    """The visible wait note, or '' when GitHub is not waiting for a required review."""
    from .codeowners import matching_paths, owners_for_paths
    from .github_sync import waiting_for_required_review

    required = _required_checks(project)
    waiting_rows = []
    for row in rows:
        ci_ok = ci_verdict(row.get("checks") or {}, required)[0] == "passed" or to_str(ticket.get("ci_state")) == "passed"
        if waiting_for_required_review(row, ci_ok):
            waiting_rows.append(row)
    if not waiting_rows:
        return ""
    names: list[str] = []
    paths: list[str] = []
    files: list[str] = []
    for row in waiting_rows:
        for name in row.get("requested_reviewers") or []:
            text = str(name)
            if text and text not in names:
                names.append(text)
        for path in row.get("files") or []:
            if str(path) not in files:
                files.append(str(path))
    codeowners = to_str(project.get("codeowners") or "")
    if codeowners:
        paths = matching_paths(codeowners, files)
        if not names:
            names = owners_for_paths(codeowners, paths or files)
    if not paths:
        paths = files[:5]
    who = ", ".join(names) if names else "a code owner"
    matched = ", ".join(paths[:5]) if paths else "protected files"
    return ("Waiting for " + who + " to approve on GitHub: this change touches protected files (" + matched + ")")


def sync_owner_wait(db: Connection, ticket: dict, now: datetime | None = None) -> str:
    """Keep an approved ticket waiting while GitHub needs a person's review. Returns 'owner_wait',
    'owner_ready', or ''."""
    from .github_sync import pr_state_row
    from .review import ticket_pr_list

    now = _utc(now)
    stamp = _stamp(now)
    current = fetch_one(db, "SELECT * FROM tickets WHERE id = :id", {"id": int(ticket["id"])})
    if current is None or to_str(current.get("status")) != "in_review":
        return ""
    ticket = current
    if to_str(ticket.get("approved_head_sha") or "") == "":
        if to_str(ticket.get("owner_wait_note") or "") != "":
            db.execute(f"UPDATE tickets SET {CLEAR_OWNER_WAIT}, updated_at = :now WHERE id = :id",
                       {"now": stamp, "id": int(ticket["id"])})
        return ""
    project = fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": to_int(ticket.get("project_id") or 0)})
    if project is None:
        return ""
    rows: list[dict] = []
    for url in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
        parsed = _parse_pr_url(url)
        found = pr_state_row(db, parsed[0], parsed[1]) if parsed else None
        if found is None:
            return ""
        rows.append(found)
    note = owner_wait_note_for(db, ticket, rows, project)
    previous = to_str(ticket.get("owner_wait_note") or "")
    if note == "":
        if previous == "":
            return ""
        db.execute(f"UPDATE tickets SET {CLEAR_OWNER_WAIT}, updated_at = :now WHERE id = :id",
                   {"now": stamp, "id": int(ticket["id"])})
        return "owner_ready"
    notified = to_int(ticket.get("owner_wait_notified") or 0)
    if previous == note and notified:
        return "owner_wait"
    db.execute("""UPDATE tickets SET owner_wait_note = :n, owner_wait_notified = 1, merge_failures = 0,
                  updated_at = :now WHERE id = :id""",
               {"n": note, "now": stamp, "id": int(ticket["id"])})
    if not notified:
        from .email import notify_owner_wait

        notify_owner_wait(db, int(project["id"]), str(ticket["ticket_key"]), str(ticket.get("summary") or ""), note)
        log_event(db, int(project["id"]), str(ticket["ticket_key"]), None, "owner_wait", {"note": note})
    return "owner_wait"


def stored_github_pr_url(url: str) -> str:
    """A github.com pull request URL rebuilt from a URL stored on the ticket, or ''."""
    parsed = _parse_pr_url(url)
    if parsed is None:
        return ""
    repo, number = parsed
    return "https://github.com/" + repo + "/pull/" + str(number)


def _login_key(value: str) -> str:
    return trim(value).lstrip("@").lower()


def _individual_login(value: str) -> str:
    """A GitHub user login, or '' for a team, an email, or empty text."""
    name = _login_key(value)
    if name == "" or "/" in name or "@" in name or " " in name:
        return ""
    return name


def _pr_approver_logins(row: dict, project: dict) -> list[str]:
    """Requested reviewers and CODEOWNERS of the changed files, as GitHub user logins."""
    from .codeowners import owners_for_paths

    names: list[str] = []
    for raw in row.get("requested_reviewers") or []:
        login = _individual_login(str(raw))
        if login and login not in names:
            names.append(login)
    files = [str(path) for path in (row.get("files") or []) if str(path)]
    for raw in owners_for_paths(to_str(project.get("codeowners") or ""), files):
        login = _individual_login(str(raw))
        if login and login not in names:
            names.append(login)
    return names


def _project_member_roles(db: Connection, project_id: int) -> dict[str, str]:
    rows = fetch_all(db, """SELECT u.login, m.role FROM project_members m JOIN users u ON u.id = m.user_id
                            WHERE m.project_id = :p AND m.status = 'approved'""", {"p": int(project_id)})
    return {_login_key(str(r.get("login") or "")): str(r.get("role") or "member")
            for r in rows if _login_key(str(r.get("login") or ""))}


def github_approve_needs_you(db: Connection, project: dict, tickets: list[dict], me_login: str, role: str,
                             epic_filter: str = "") -> list[dict]:
    """Needs-you rows for tickets waiting on a GitHub approval, one per pull request that still waits."""
    from .github_sync import pr_state_row, waiting_for_required_review
    from .review import ticket_pr_list

    me = _login_key(me_login)
    members = _project_member_roles(db, int(project["id"]))
    rows: list[dict] = []
    for ticket in tickets:
        if epic_filter != "" and ticket.get("epic") != epic_filter:
            continue
        if to_str(ticket.get("status")) != "in_review" or trim(to_str(ticket.get("owner_wait_note") or "")) == "":
            continue
        key = str(ticket["ticket_key"])
        ci_ok = to_str(ticket.get("ci_state")) == "passed"
        for stored in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
            href = stored_github_pr_url(stored)
            parsed = _parse_pr_url(stored)
            if href == "" or parsed is None:
                continue
            pr = pr_state_row(db, parsed[0], parsed[1])
            if pr is None or not waiting_for_required_review(pr, ci_ok):
                continue
            author = _login_key(str(pr.get("author_login") or ""))
            if me != "" and me == author:
                continue
            matched = [login for login in _pr_approver_logins(pr, project)
                       if login in members and login != author]
            if matched:
                if me not in matched:
                    continue
            elif role not in ("owner", "admin"):
                continue
            rows.append({"kind": "github_approve", "key": key, "pr_url": href})
    return rows


def ci_tick(db: Connection, now: datetime | None = None) -> str:
    """The worker's pass over tickets awaiting CI: the no-CI timeout needs a clock, not a webhook."""
    notes = []
    for ticket in fetch_all(db, """SELECT t.* FROM tickets t JOIN projects p ON p.id = t.project_id
                                   WHERE t.status = 'in_review' AND t.ci_state = 'pending' AND p.github_repo <> ''"""):
        result = evaluate_ticket(db, ticket, now)
        if result:
            notes.append(str(ticket["ticket_key"]) + " " + result)
    return ", ".join(notes)


def review_stale_tick(db: Connection, now: datetime | None = None) -> str:
    """An in-review ticket whose reviewer has not heartbeated lately goes back to ready for review."""
    from .runner import agent_quiet_seconds

    now = _utc(now)
    stamp = _stamp(now)
    quiet = agent_quiet_seconds()
    notes: list[str] = []
    with transaction(db):
        rows = fetch_all(db, """SELECT t.*, r.id AS stale_run_id, r.last_heartbeat, r.started_at
                                FROM tickets t
                                JOIN job_runs r ON r.id = t.review_run_id AND r.ended_at = ''
                                WHERE t.status = 'in_review' AND t.reviewer_user_id IS NOT NULL""")
        if rows:
            lock_project(db, *[int(r["project_id"]) for r in rows])
            rows = fetch_all(db, """SELECT t.*, r.id AS stale_run_id, r.last_heartbeat, r.started_at
                                    FROM tickets t
                                    JOIN job_runs r ON r.id = t.review_run_id AND r.ended_at = ''
                                    WHERE t.status = 'in_review' AND t.reviewer_user_id IS NOT NULL""")
        for ticket in rows:
            touch = trim(to_str(ticket.get("last_heartbeat") or "")) or trim(to_str(ticket.get("started_at") or ""))
            ts = _unix(touch)
            if ts is None or now.timestamp() - ts < quiet:
                continue
            run = fetch_one(db, "SELECT * FROM job_runs WHERE id = :id", {"id": str(ticket["stale_run_id"])})
            if run is None:
                continue
            notes.append(str(ticket["ticket_key"]) + " " + _free_review(db, run, now) + " (stale)")
            _close_run(db, str(run["id"]), "stale", now)
            log_event(db, int(run["project_id"]), to_str(run["ticket_key"]), None, "job_expired",
                      {"kind": "review", "run_id": str(run["id"]), "user": _login(db, run["user_id"]), "stale": True})
    return ", ".join(notes)


def owner_wait_tick(db: Connection, now: datetime | None = None) -> str:
    """Re-check approved in-review tickets: a missed webhook must not leave a wait stuck, or skip one."""
    notes = []
    for ticket in fetch_all(db, """SELECT t.* FROM tickets t JOIN projects p ON p.id = t.project_id
                                   WHERE t.status = 'in_review' AND t.approved_head_sha <> '' AND p.github_repo <> ''"""):
        result = sync_owner_wait(db, ticket, now)
        if result:
            notes.append(str(ticket["ticket_key"]) + " " + result)
    return ", ".join(notes)


def merged_need_help_tick(db: Connection, now: datetime | None = None) -> str:
    """A need_help ticket whose pull requests were already merged becomes done, with no new webhook.
    The same pass compares the stored pull request state and may suggest moving the ticket to to-do."""
    notes = []
    for ticket in fetch_all(db, """SELECT t.* FROM tickets t JOIN projects p ON p.id = t.project_id
                                   WHERE t.status = 'need_help' AND t.pr_urls <> '' AND p.github_repo <> ''"""):
        result = evaluate_ticket(db, ticket, now)
        if result:
            notes.append(str(ticket["ticket_key"]) + " " + result)
    return ", ".join(notes)


def tick(db: Connection, now: datetime | None = None) -> str:
    """The worker's jobs step: expired leases, stale reviews, the CI timeouts, then blocked tickets whose
    pull requests are already merged or whose stored pull request state may mean the cause is fixed."""
    bits = [b for b in (expire_leases(db, now), review_stale_tick(db, now), ci_tick(db, now), owner_wait_tick(db, now),
                        merged_need_help_tick(db, now)) if b]
    return "; ".join(bits)


# --- board fields --------------------------------------------------------------------------------------------------

def board_fields(db: Connection, tickets: list[dict]) -> dict[str, dict]:
    """For each ticket: claim, reviewer, author, assignee (people as {id, login, avatar_url}), ci_state and
    usage_total, for the cards."""
    keys = [str(t["ticket_key"]) for t in tickets]
    users: dict[int, dict] = {}
    ids = {int(t[c]) for t in tickets for c in ("claim_user_id", "reviewer_user_id", "author_user_id", "assignee_id",
                                                "approved_by_user_id") if t.get(c) is not None}
    for uid in ids:
        found = _user_brief(db, uid)
        if found:
            users[uid] = found
    runs = {str(r["id"]): r for r in fetch_all(db, "SELECT * FROM job_runs WHERE ended_at = ''")}
    usage = ticket_usage_totals(db, keys)

    def person(value: Any) -> dict | None:
        return None if value is None else users.get(int(value))

    out: dict[str, dict] = {}
    for t in tickets:
        key = str(t["ticket_key"])
        claim = None
        if t.get("claim_user_id") is not None and str(t.get("status")) == "in_progress":
            run = runs.get(to_str(t.get("claim_run_id") or ""), {})
            claim = {**(person(t["claim_user_id"]) or {"id": int(t["claim_user_id"]), "login": "", "avatar_url": ""}),
                     "machine": str(t.get("claim_machine") or ""), "agent": str(t.get("claim_agent") or ""),
                     "model": str(run.get("model") or ""),
                     "since": str(run.get("started_at") or ""), "last_heartbeat": str(run.get("last_heartbeat") or ""),
                     "lease_expires_at": str(t.get("lease_expires_at") or "")}
        reviewer = None
        if t.get("reviewer_user_id") is not None:
            run = runs.get(to_str(t.get("review_run_id") or ""), {})
            reviewer = {**(person(t["reviewer_user_id"]) or {"id": int(t["reviewer_user_id"]), "login": "", "avatar_url": ""}),
                        "machine": str(run.get("machine") or ""), "agent": str(run.get("agent") or ""),
                        "model": str(run.get("model") or ""),
                        "since": str(run.get("started_at") or ""), "last_heartbeat": str(run.get("last_heartbeat") or ""),
                        "lease_expires_at": str(t.get("review_lease_expires_at") or "")}
        out[key] = {
            "claim": claim,
            "reviewer": reviewer,
            "author": person(t.get("author_user_id")),
            "assignee": person(t.get("assignee_id")),
            "approved_by": person(t.get("approved_by_user_id")) if to_str(t.get("approved_head_sha") or "") != "" else None,
            "merging": to_str(t.get("merge_run_id") or "") != "",
            "owner_wait_note": str(t.get("owner_wait_note") or ""),
            "ci_state": str(t.get("ci_state") or ""),
            "review_rounds": to_int(t.get("review_rounds") or 0),
            "usage_total": usage.get(key),
        }
    return out


def set_assignee(db: Connection, owner: dict, key: str, user_id: int | None) -> dict:
    """An owner assigns a ticket to an approved member (their agent gets it first; nobody else's does), or
    clears it."""
    from .tickets import load_ticket

    ticket = load_ticket(db, key)
    pid = to_int(ticket.get("project_id") or 0)
    if user_id is not None:
        member = fetch_one(db, """SELECT 1 FROM project_members WHERE project_id = :p AND user_id = :u
                                  AND status = 'approved'""", {"p": pid, "u": int(user_id)})
        if member is None:
            raise ValueError("Only an approved member of the project can be assigned.")
    with transaction(db):
        lock_project(db, pid)
        db.execute("UPDATE tickets SET assignee_id = :u, updated_at = :now WHERE id = :id",
                   {"u": user_id, "now": _stamp(_utc(None)), "id": int(ticket["id"])})
        log_event(db, pid, key, owner, "ticket_assigned", {"assignee": _login(db, user_id) if user_id else ""})
    return {"key": key, "assignee": _user_brief(db, user_id)}
