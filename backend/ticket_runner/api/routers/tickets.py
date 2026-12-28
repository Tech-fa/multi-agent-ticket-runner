"""The board and every ticket action of index.php, plus chat.php."""

from __future__ import annotations

import os
import re
import psycopg

from fastapi import APIRouter, Request

from ...db import Connection, fetch_all
from ... import coerce
from ...config import env_value
from ..deps import (
    SIGNED_IN,
    ApiError,
    Db,
    attachments_dir,
    chrome_hue,
    confirmed,
    natural_key,
    ok,
    project_role,
    reconcile,
    require_project_member,
    require_project_owner,
    require_web_session,
    user_of,
    via_bearer,
    writes_as_proposal,
)
from ..forms import php_files, post_from_ticket_input, read_body, text
from ..openapi import MEMBER, OWNER, PROPOSE, SIGNED_IN_ERRORS, describe
from .. import schemas as s
from ..schemas import json_body
from .projects import project_out
from .proposals import send_proposal
from ...services.events import log_event

PROPOSAL_202 = {202: {"model": s.ProposalSent, "description": "The caller is a member: the change waits for an owner."}}
from ...services.tickets import TEST_NEEDS, ticket_test_needs

router = APIRouter(prefix="/api", tags=["tickets"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)

EPIC_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,19}")
HOST_RE = re.compile(r"https://(?:github\.com|bitbucket\.org)/")


# --- pieces of a card --------------------------------------------------------------------------------

def attachment_out(row: dict) -> dict:
    from ...services.tickets import attachment_is_image

    fid = int(row["id"])
    return {
        "id": fid,
        "filename": str(row["filename"]),
        "mime": str(row["mime"]),
        "size": int(row["size"]),
        "is_image": attachment_is_image(str(row["mime"])),
        "url": "/api/files/" + str(fid),
        "created_at": str(row.get("created_at") or ""),
    }


def pr_links(pr_urls: str) -> list[dict]:
    """index.php pr_chips(): a numbered PR link, a plain pull request link, or text that is not a link."""
    from ...services.forge import forge_kind, forge_label, forge_pr_number

    out = []
    for url in re.split(r"\r\n|\n|\r", pr_urls):
        url = url.strip()
        if url == "":
            continue
        number = forge_pr_number(url)
        if number is not None:
            out.append({"url": url, "number": number, "label": "PR " + str(number), "host": forge_label(forge_kind(url))})
        elif HOST_RE.match(url):
            out.append({"url": url, "number": None, "label": "Pull request", "host": ""})
        else:
            out.append({"url": None, "number": None, "label": url, "host": ""})
    return out


def pr_comments(raw: str) -> list[dict]:
    """index.php pr_comments_html() as data."""
    from ...services.review import pr_comments_list

    out = []
    for row in pr_comments_list(raw):
        body = str(row.get("body") or "").strip()
        if body == "":
            continue
        author = str(row.get("author") or "").strip()
        url = str(row.get("url") or "")
        out.append({"author": author if author != "" else "Comment", "body": body, "url": url if HOST_RE.match(url) else None})
    return out


def has_agent_log(key: str) -> bool:
    from ...services.runner import ticket_agent_file

    path = ticket_agent_file(key, "log")
    return os.path.isfile(path) and os.path.getsize(path) > 0


def requirement_text(db: Connection, project_id: int) -> dict[str, str]:
    from ...services.workitems import work_item_meta

    out: dict[str, str] = {}
    decoded = coerce.json_decode(work_item_meta(db, project_id).get("requirements", "{}") or "{}")
    for rid, req in coerce.items(decoded or {}):
        if isinstance(req, dict):
            out[str(rid)] = str(req.get("text") or "")
    return out


def glossary(db: Connection, project_id: int) -> dict[str, str]:
    from ...services.workitems import work_item_meta

    out: dict[str, str] = {}
    for entry in coerce.values(coerce.json_decode(work_item_meta(db, project_id).get("glossary", "[]") or "[]") or []):
        if isinstance(entry, dict) and "term" in entry and "definition" in entry:
            out[str(entry["term"])] = str(entry["definition"])
    return out


def _needs_human(ticket: dict, epic_row: dict | None) -> bool:
    if coerce.to_int(ticket.get("human_approval") or 0) == 1:
        return True
    return epic_row is not None and coerce.to_int(epic_row.get("human_approval") or 0) == 1


def _help_ready(ticket: dict) -> dict | None:
    from ...services.need_help import help_ready_out

    return help_ready_out(ticket)


def ticket_out(ticket: dict, *, status_by_key: dict[str, str], files: list[dict], epics: dict,
               req_text: dict[str, str], board: bool = False) -> dict:
    """Everything a card shows. The spec is decoded; links between tickets are keys."""
    from ...services.log_scrub import board_help_note
    from ...services.tickets import blocked_from_label, estimate_input
    from ...services.workitems import criterion_covers, dependency_blockers, item_requirement_ids, ticket_dependencies, ticket_spec

    key = str(ticket["ticket_key"])
    status = str(ticket["status"])
    spec = ticket_spec(ticket)
    epic = str(ticket.get("epic") or "")
    epic_row = epics.get(epic) if epic != "" else None
    blockers = dependency_blockers(ticket, status_by_key) if status == "todo" else {}
    reqs = []
    if isinstance(spec, dict):
        for rid in item_requirement_ids(spec):
            proved_by = [str(ac.get("id", "")) for ac in coerce.values(spec.get("acceptance_criteria", []))
                         if isinstance(ac, dict) and rid in criterion_covers(ac)]
            reqs.append({"id": rid, "text": req_text.get(rid, ""), "proved_by": proved_by})
    criteria = []
    if isinstance(spec, dict):
        for ac in coerce.values(spec.get("acceptance_criteria", [])):
            if isinstance(ac, dict):
                criteria.append({**ac, "covers": criterion_covers(ac)})
    return {
        "key": key,
        "id": int(ticket["id"]),
        "project_id": coerce.to_int(ticket.get("project_id") or 0),
        "status": status,
        "summary": str(ticket["summary"]),
        "description": str(ticket["description"]),
        "epic": epic,
        "epic_name": str(epic_row["name"]) if epic_row else epic,
        "epic_description": str(epic_row.get("description") or "") if epic_row else "",
        "epic_hue": chrome_hue(epic) if epic != "" else None,
        "phase": None if ticket.get("phase") is None else coerce.to_int(ticket["phase"]),
        "priority": str(ticket.get("priority") or ""),
        "estimate_days": None if ticket.get("estimate_days") is None else coerce.to_float(ticket["estimate_days"]),
        "estimate_label": estimate_input(ticket.get("estimate_days")),
        "max_minutes": coerce.to_int(ticket["max_minutes"]) if coerce.to_int(ticket.get("max_minutes") or 0) > 0 else None,
        "bug_of": str(ticket.get("bug_of") or ""),
        "test_needs": ticket_test_needs(ticket),
        "test_instructions": str(ticket.get("test_instructions") or ""),
        "help_note": board_help_note(str(ticket.get("help_note") or ""), status) if board else str(ticket.get("help_note") or ""),
        "help_steps": str(ticket.get("help_steps") or "") if status == "need_help" else "",
        "help_reply": str(ticket.get("help_reply") or "") if status == "need_help" else "",
        "help_ready": _help_ready(ticket) if status == "need_help" else None,
        "blocked_from": str(ticket.get("blocked_from") or "") if status == "need_help" else "",
        "blocked_from_label": blocked_from_label(str(ticket.get("blocked_from") or ""))
        if status == "need_help" and str(ticket.get("blocked_from") or "") != "" else "",
        "evidence": str(ticket.get("evidence") or ""),
        "pr_urls": [u.strip() for u in re.split(r"\r\n|\n|\r", str(ticket.get("pr_urls") or "")) if u.strip() != ""],
        "prs": pr_links(str(ticket.get("pr_urls") or "")),
        "pr_comments": pr_comments(str(ticket.get("pr_comments") or "")),
        "review_first": status == "todo" and coerce.to_int(ticket.get("claim_boost") or 0) > 0,
        "human_approval": coerce.to_int(ticket.get("human_approval") or 0) == 1,
        "needs_human_approval": _needs_human(ticket, epic_row),
        "owner_wait_note": str(ticket.get("owner_wait_note") or ""),
        "depends_on": ticket_dependencies(ticket),
        "blockers": [{"key": k, "status": v} for k, v in blockers.items()],
        "spec": spec,
        "criteria": criteria,
        "requirements": reqs,
        "files": [attachment_out(f) for f in files],
        "has_log": has_agent_log(key),
        "blocked_for": None,
        "can_answer": False,
        "human_need": None,
        "editable": status != "in_progress",
        "created_at": str(ticket.get("created_at") or ""),
        "updated_at": str(ticket.get("updated_at") or ""),
    }


def _project_of(db: Connection, ticket: dict) -> dict:
    from ...services.projects import project_by_id

    project = project_by_id(db, coerce.to_int(ticket.get("project_id") or 0))
    if project is None:
        raise ApiError(404, "That project does not exist.")
    return project


def _ticket_or_404(db: Connection, key: str) -> dict:
    from ...services.tickets import load_ticket

    try:
        return load_ticket(db, key)
    except ValueError:
        raise ApiError(404, "That ticket does not exist.") from None


def _ticket_for(db: Connection, request: Request, key: str, write: bool = False, propose: bool = False) -> tuple[dict, str]:
    """(ticket, role). Someone outside the ticket's project gets 404, as if it did not exist. With
    write=True, a member gets 403: only an owner (or the admin) does it. With propose=True a member gets
    through, and the caller turns the change into a proposal."""
    ticket = _ticket_or_404(db, key)
    project_id = coerce.to_int(ticket.get("project_id") or 0)
    if project_id == 0 and project_role(db, user_of(request), 0) == "admin":
        return ticket, "admin"  # a legacy ticket with no project: only the admin reaches it
    try:
        if write and not propose:
            _, role = require_project_owner(db, request, project_id)
        else:
            _, role = require_project_member(db, request, project_id)
    except ApiError as e:
        if e.status_code == 404:
            raise ApiError(404, "That ticket does not exist.") from None
        raise
    return ticket, role


def _pending(db: Connection, project_id: int) -> int:
    from ...services.proposals import pending_count

    return pending_count(db, project_id)


def _log(db: Connection, request: Request, project_id: int, key: str, kind: str, detail: dict | None = None) -> None:
    """An owner's direct change, for the ticket history."""
    from ...services.events import log_event

    log_event(db, project_id, key, user_of(request), kind, {**(detail or {}), "via": "agent" if via_bearer(request) else "web"})


# --- the board ---------------------------------------------------------------------------------------

TICKET_PAGE_DEFAULT = 20
TICKET_PAGE_MAX = 50


def _wants_tickets(value: str) -> bool:
    return str(value).strip().lower() not in ("0", "false", "no")


def _matches_query(ticket: dict, q: str) -> bool:
    needle = q.strip().casefold()
    if needle == "":
        return True
    key = str(ticket.get("ticket_key") or "").casefold()
    summary = str(ticket.get("summary") or "").casefold()
    description = str(ticket.get("description") or "").casefold()
    return needle in key or needle in summary or needle in description


def _page_int(raw: int, name: str, minimum: int, maximum: int | None = None) -> int:
    if raw < minimum or (maximum is not None and raw > maximum):
        bound = f"{minimum} to {maximum}" if maximum is not None else f"at least {minimum}"
        raise ApiError(400, name + " must be " + bound + ".")
    return raw


def _board_state(db: Connection, request: Request, project_id: int, epic: str) -> dict:
    from ...services.jobs import board_fields
    from ...services.presence import project_agents
    from ...services.projects import project_by_id
    from ...services.tickets import attachments_by_ticket, board_column_key, list_tickets, order_column
    from ...services.workitems import list_epics

    _, role = require_project_member(db, request, project_id, remember=True)
    runner_error = reconcile(db)
    project = project_by_id(db, project_id)
    assert project is not None
    all_tickets = list_tickets(db, project_id)
    epics = list_epics(db, project_id)
    status_by_key: dict[str, str] = {}
    progress: dict[str, dict[str, int]] = {}
    for t in all_tickets:
        status_by_key[str(t["ticket_key"])] = str(t["status"])
        e = str(t.get("epic") or "")
        if e != "":
            p = progress.setdefault(e, {"total": 0, "done": 0})
            p["total"] += 1
            if t["status"] == "done":
                p["done"] += 1
    epic_filter = epic if epic != "" and epic in epics else ""
    grouped: dict[str, list[dict]] = {}
    for t in all_tickets:
        if epic_filter != "" and t.get("epic") != epic_filter:
            continue
        grouped.setdefault(board_column_key(t), []).append(t)
    last_runner: dict[str, dict] = {}
    for r in fetch_all(db, """SELECT DISTINCT ON (r.ticket_key) r.ticket_key, u.id, u.login FROM job_runs r
                              JOIN users u ON u.id = r.user_id WHERE r.project_id = :p AND r.ticket_key <> ''
                              ORDER BY r.ticket_key, r.started_at DESC, r.seq DESC""", {"p": project_id}):
        last_runner[str(r["ticket_key"])] = {"id": int(r["id"]), "login": str(r["login"])}
    user = user_of(request)
    me = int(user["id"])
    login = str(user.get("login") or "")
    ordered = {status: order_column(grouped.get(status, []), status) for status in grouped}
    if "need_help" in ordered:
        from ...services.human_need import viewer_can_act

        waiting = ordered["need_help"]
        ordered["need_help"] = sorted(
            waiting,
            key=lambda t: 0 if viewer_can_act(
                t, role=role, login=login, user_id=me,
                last_runner=last_runner.get(str(t["ticket_key"])),
            ) else 1,
        )
    return {
        "role": role,
        "runner_error": runner_error,
        "project": project,
        "all_tickets": all_tickets,
        "epics": epics,
        "status_by_key": status_by_key,
        "progress": progress,
        "epic_filter": epic_filter,
        "ordered": ordered,
        "files": attachments_by_ticket(db),
        "req_text": requirement_text(db, project_id),
        "job_fields": board_fields(db, all_tickets),
        "last_runner": last_runner,
        "with_runs": set(last_runner),
        "me": me,
        "login": login,
        "agents": project_agents(db, project_id),
    }


def _card_for_board(state: dict, ticket: dict, status: str, index: int, cards: list[dict], *, movable: bool) -> dict:
    card = ticket_out(ticket, status_by_key=state["status_by_key"], files=state["files"].get(str(ticket["ticket_key"]), []),
                      epics=state["epics"], req_text=state["req_text"], board=True)
    card.update(state["job_fields"].get(str(ticket["ticket_key"]), {}))
    card["has_log"] = card["has_log"] or str(ticket["ticket_key"]) in state["with_runs"]
    if status == "ready_for_review":
        card["review_wait"] = review_wait(card, state["agents"])
    ticket_status = str(ticket.get("status") or "")
    who = state["last_runner"].get(str(ticket["ticket_key"]))
    if ticket_status == "need_help":
        card["blocked_for"] = who
        card["can_answer"] = state["role"] in ("owner", "admin") or (who is not None and who["id"] == state["me"])
    from ...services.human_need import human_need_for_viewer

    card["human_need"] = human_need_for_viewer(
        ticket, role=state["role"], login=state["login"], user_id=state["me"], last_runner=who,
    )
    boosted = coerce.to_int(ticket.get("claim_boost") or 0) > 0
    prev = cards[index - 1] if index > 0 else None
    nxt = cards[index + 1] if index + 1 < len(cards) else None
    card["position"] = index + 1
    card["movable"] = movable
    card["can_move_up"] = not (prev is None or (status == "todo" and not boosted and coerce.to_int(prev.get("claim_boost") or 0) > 0))
    card["can_move_down"] = not (nxt is None or (status == "todo" and boosted and coerce.to_int(nxt.get("claim_boost") or 0) == 0))
    return card


def _needs_you(db: Connection, state: dict) -> list[dict]:
    from ...services.jobs import github_approve_needs_you

    rows: list[dict] = []
    epic_filter = state["epic_filter"]
    for t in state["all_tickets"]:
        if epic_filter != "" and t.get("epic") != epic_filter:
            continue
        key = str(t["ticket_key"])
        if t["status"] == "need_help":
            who = state["last_runner"].get(key)
            can_answer = state["role"] in ("owner", "admin") or (who is not None and who["id"] == state["me"])
            if can_answer:
                rows.append({"kind": "answer", "key": key})
        elif t["status"] == "human_approval" and state["role"] in ("owner", "admin"):
            rows.append({"kind": "approve", "key": key})
    rows.extend(github_approve_needs_you(
        db, state["project"], state["all_tickets"], str(state.get("login") or ""),
        str(state["role"]), epic_filter,
    ))
    return rows


@router.get("/projects/{project_id}/board", summary="The board",
            description=describe(MEMBER, "Project details and column counts. ?epic= filters. ?tickets=0 leaves the cards out."))
def board(project_id: int, request: Request, epic: str = "", tickets: str = "1", db: Connection = Db):
    from ...services.forge import forge_checkout_problem
    from ...services.tickets import ticket_columns

    state = _board_state(db, request, project_id, epic)
    include_tickets = _wants_tickets(tickets)
    out_columns = []
    for status, label in ticket_columns().items():
        cards = state["ordered"].get(status, [])
        out_cards = []
        if include_tickets:
            movable = status != "in_progress" and state["epic_filter"] == ""
            for i, t in enumerate(cards):
                out_cards.append(_card_for_board(state, t, status, i, cards, movable=movable))
        out_columns.append({"status": status, "label": label, "count": len(cards), "tickets": out_cards})
    project = state["project"]
    role = state["role"]
    # The directory fields are for a checkout on the server (legacy): a GitHub project never uses them.
    on_github = str(project.get("github_repo") or "") != ""
    problems = []
    for field, label in (("directory", "project directory"), ("cypress_directory", "Cypress tests directory")):
        value = "" if on_github else str(project.get(field) or "")
        problem = forge_checkout_problem(value) if value != "" else ""
        if problem != "":
            problems.append({"field": field, "label": label, "problem": problem,
                             "message": "Pull requests cannot be opened: the " + label + " " + problem + "."})
    progress = state["progress"]
    epics = state["epics"]
    return ok({
        "project": project_out(project, role),
        "role": role,
        "can_edit": role in ("owner", "admin"),
        "can_propose": role == "member",
        "pending_proposals": _pending(db, project_id) if role in ("owner", "admin") else None,
        "runner_error": state["runner_error"],
        "directory_missing": not on_github and str(project.get("directory") or "") == "",
        "checkout_problems": problems,
        "epic_filter": state["epic_filter"],
        "epics": [
            {"id": eid, "name": str(e["name"]), "description": str(e.get("description") or ""), "hue": chrome_hue(eid),
             "done": progress.get(eid, {}).get("done", 0), "total": progress.get(eid, {}).get("total", 0)}
            for eid, e in epics.items()
        ],
        "columns": out_columns,
        "total": len(state["all_tickets"]),
        "requirements": state["req_text"],
        "glossary": glossary(db, project_id),
        "agents": state["agents"],
        "needs_you": _needs_you(db, state),
    })


@router.get("/projects/{project_id}/tickets", summary="Tickets in one board column",
            description=describe(MEMBER, "A page of cards in one column. ?q= searches key, name or description. ?epic= filters."))
def project_tickets(project_id: int, request: Request, column: str = "", epic: str = "", q: str = "",
                    offset: int = 0, limit: int = TICKET_PAGE_DEFAULT, label: str = "", db: Connection = Db):
    from ...services.human_need import KINDS, OLD_COLUMN_LABEL, human_need_kind
    from ...services.tickets import ticket_columns

    columns = ticket_columns()
    requested = column
    label_filter = ""
    if column in OLD_COLUMN_LABEL:
        label_filter = OLD_COLUMN_LABEL[column]
        column = "need_help"
    if column not in columns:
        raise ApiError(400, "Choose a board column.")
    asked_label = label.strip()
    if asked_label != "":
        if asked_label not in KINDS:
            raise ApiError(400, "Choose a Needs human label.")
        label_filter = asked_label
    offset = _page_int(offset, "Offset", 0)
    limit = _page_int(limit, "Limit", 1, TICKET_PAGE_MAX)
    state = _board_state(db, request, project_id, epic)
    ordered = [t for t in state["ordered"].get(column, []) if _matches_query(t, q)]
    if label_filter != "":
        ordered = [t for t in ordered if human_need_kind(t) == label_filter]
    page = ordered[offset:offset + limit]
    searching = q.strip() != ""
    movable = column != "in_progress" and state["epic_filter"] == "" and not searching
    cards = []
    for i, t in enumerate(page):
        cards.append(_card_for_board(state, t, column, offset + i, ordered, movable=movable))
    return ok({
        "column": requested,
        "label": columns[column],
        "count": len(ordered),
        "tickets": cards,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(cards) < len(ordered),
        "q": q.strip(),
        "epic_filter": state["epic_filter"],
    })


def review_wait(card: dict, agents: dict) -> str:
    """Why an in-review ticket has nobody reviewing it ('' when someone is, or it is approved)."""
    if card.get("reviewer") or card.get("approved_by"):
        return ""
    ci = str(card.get("ci_state") or "")
    if ci == "pending":
        return "Waiting for CI before a review."
    if ci == "failed":
        return "CI failed: it goes back to its author."
    if ci == "none":
        return "No CI checks ran on the pull request."
    if agents["connected"] == 0:
        return "Waiting for a reviewer: no agent is connected. The next trun that connects reviews it."
    if all(a["state"] == "limited" for a in agents["agents"]):
        return "Waiting for a reviewer: every connected agent has reached its token budget."
    needs = [n for n in (card.get("test_needs") or []) if n]
    if needs:
        able = [a for a in agents["agents"] if a["state"] != "limited" and set(needs) <= set(a.get("can") or [])]
        if not able:
            return _cannot_test_wait(needs)
    author = (card.get("author") or {}).get("id")
    if author is not None and all(a["user_id"] == author for a in agents["agents"] if a["state"] != "limited"):
        login = (card.get("author") or {}).get("login") or "the author"
        return f"Waiting for a reviewer: only {login}'s agent is connected, so it reviews its own pull request next."
    return "Waiting for a reviewer: the next free agent takes it."


_TEST_WAIT = {
    "browser": "use a browser",
    "desktop": "use a desktop app",
    "mobile": "use a mobile simulator",
}


def _cannot_test_wait(needs: list[str]) -> str:
    bits = [_TEST_WAIT.get(n, n) for n in needs]
    what = bits[0] if len(bits) == 1 else ", ".join(bits[:-1]) + " and " + bits[-1]
    how = ""
    if "browser" in needs:
        how = ' Add a browser tool to the agent and start trun again, or run "trun can browser" if it already has one.'
    elif needs:
        how = " Set what the agent can test with trun can."
    return f"Waiting for a reviewer that can {what}. No connected agent can.{how}"


# --- epics -----------------------------------------------------------------------------------------

def _log_epic(db: Connection, request: Request, project_id: int, epic_id: str) -> None:
    log_event(db, project_id, "", user_of(request), "epic_added", {"id": epic_id, "via": "agent" if via_bearer(request) else "web"})


@router.post("/projects/{project_id}/epics", status_code=201, summary="Add an epic", response_model=s.EpicSaved,
             openapi_extra=json_body(s.EpicIn, form_too=True), responses=PROPOSAL_202,
             description=describe(PROPOSE, """\
`{name, description?, id?}`. An empty id gets the next free E01-style id. 400 when: the name is empty or over 250
characters, the description is over 8000 characters, the id does not look like E01, or the id is already taken."""))
async def epic_add(project_id: int, request: Request, db: Connection = Db):
    from ...services.epics import add_epic

    project, role = require_project_member(db, request, project_id)
    body, _ = await read_body(request)
    fields = {k: text(body, k) for k in ("id", "name", "description")}
    if writes_as_proposal(db, request, project, role):
        return send_proposal(db, request, project, "epic_add", "", fields, body)
    new = add_epic(db, project_id, fields)
    _log_epic(db, request, project_id, new)
    return ok({"id": new, "notice": "Added " + new + "."}, 201)


# --- the ticket form ---------------------------------------------------------------------------------

def form_options(db: Connection, project_id: int, self_key: str, input: dict) -> dict:
    """What the ticket form offers: epics, dependency choices grouped by epic, priorities, requirement texts."""
    from ...services.tickets import list_tickets
    from ...services.workitems import list_epics

    epics = list_epics(db, project_id)
    choices = [t for t in list_tickets(db, project_id) if str(t["ticket_key"]) != self_key]
    choices.sort(key=lambda t: natural_key(str(t["ticket_key"])))
    known = {str(t["ticket_key"]) for t in choices}
    groups: dict[str, list[dict]] = {}
    for t in choices:
        group = str(t.get("epic") or "") or "Other tickets"
        groups.setdefault(group, []).append({"key": str(t["ticket_key"]), "summary": str(t["summary"]), "status": str(t["status"])})
    priority_now = str(input.get("priority") or "")
    priorities = ["must", "should", "could"]
    if priority_now != "" and priority_now not in priorities:
        priorities.append(priority_now)
    try:
        default_minutes = coerce.to_int(env_value("WATCHDOG_MAX_MINUTES", "45")) or 45
    except RuntimeError:
        default_minutes = 45
    return {
        "epics": [{"id": eid, "name": str(e["name"]), "description": str(e.get("description") or "")} for eid, e in epics.items()],
        "dependency_groups": [
            {"group": g, "label": g + (" " + str(epics[g]["name"]) if g in epics else ""), "tickets": items}
            for g, items in groups.items()
        ],
        "missing_dependencies": [d for d in input.get("depends_on", []) if d not in known],
        "priorities": priorities,
        "requirements": requirement_text(db, project_id),
        "max_minutes_default": default_minutes,
        "test_needs": [{"id": k, "label": v} for k, v in TEST_NEEDS.items()],
    }


@router.get("/projects/{project_id}/ticket-form", summary="A blank ticket form", description=describe(MEMBER, "The \"input\" shape POST .../tickets takes. ?bug_of=KEY pre-fills a bug report."))
def new_ticket_form(project_id: int, request: Request, epic: str = "", bug_of: str = "", db: Connection = Db):
    """The blank form behind the plus button. bug_of pre-fills "Report a bug in this ticket"."""
    from ...services.tickets import list_tickets, ticket_input_from_row
    from ...services.workitems import list_epics

    require_project_member(db, request, project_id, remember=True)
    epic_filter = epic if epic != "" and epic in list_epics(db, project_id) else ""
    blank = {"ticket_key": "", "status": "todo", "summary": "", "description": "", "epic": epic_filter, "priority": "",
             "phase": None, "estimate_days": None, "depends_on": "", "spec": ""}
    input = ticket_input_from_row(blank)
    bug = bug_of.strip()
    if bug != "" and any(str(t["ticket_key"]) == bug for t in list_tickets(db, project_id)):
        input["bug_of"] = bug
        input["summary"] = "Bug in " + bug + ": "
    return ok({"input": input, "details_open": True, "options": form_options(db, project_id, "", input)})


@router.get("/tickets/{key}", summary="Get a ticket", description=describe(MEMBER, "The ticket with its edit form (input is null while it is in progress)."))
def ticket_get(key: str, request: Request, db: Connection = Db):
    """One ticket with its edit form. input is null while it is in progress (it cannot be edited)."""
    from ...services.tickets import list_ticket_attachments, ticket_form_has_details, ticket_input_from_row
    from ...services.workitems import list_epics, ticket_spec, ticket_status_map

    ticket, role = _ticket_for(db, request, key)
    project_id = coerce.to_int(ticket.get("project_id") or 0)
    from ...services.jobs import board_fields

    card = ticket_out(ticket, status_by_key=ticket_status_map(db), files=list_ticket_attachments(db, key),
                      epics=list_epics(db, project_id), req_text=requirement_text(db, project_id))
    card.update(board_fields(db, [ticket]).get(key, {}))
    if str(ticket.get("status") or "") == "in_review":
        from ...services.presence import project_agents

        card["review_wait"] = review_wait(card, project_agents(db, project_id))
    from ...services.human_need import human_need_for_viewer
    from ...services.tickets import blocked_for

    who = blocked_for(db, key)
    if str(ticket.get("status") or "") == "need_help":
        card["blocked_for"] = who
        card["can_answer"] = role in ("owner", "admin") or (who is not None and who["id"] == int(user_of(request)["id"]))
    me = user_of(request)
    card["human_need"] = human_need_for_viewer(
        ticket, role=role, login=str(me.get("login") or ""), user_id=int(me["id"]), last_runner=who,
    )
    editable = ticket["status"] != "in_progress"
    input = ticket_input_from_row(ticket) if editable else None
    spec = ticket_spec(ticket)
    context = spec.get("context") if isinstance(spec, dict) and isinstance(spec.get("context"), dict) else {}
    needed_by = []
    for entry in coerce.values(context.get("needed_by") or []):
        if isinstance(entry, dict) and "id" in entry:
            needed_by.append({"id": str(entry["id"]), "title": str(entry.get("title") or "")})
    return ok({
        "ticket": card,
        "editable": editable,
        "role": role,
        "can_edit": role in ("owner", "admin"),
        "can_propose": role == "member",
        "input": input,
        "details_open": input is not None and (spec is not None or ticket_form_has_details(input)),
        "needed_by": needed_by,
        "options": form_options(db, project_id, key, input or {}) if input is not None else None,
    })


@router.post("/projects/{project_id}/tickets", status_code=201, summary="Create a ticket", description=describe(PROPOSE, "JSON (the \"input\" shape of GET .../ticket-form), or multipart with a \"data\" JSON field and files."))
async def ticket_create(project_id: int, request: Request, db: Connection = Db):
    """Create from the full form. JSON (the "input" shape), or multipart with a "data" JSON field and files."""
    from ...services.tickets import create_ticket_from_form, save_uploaded_files, ticket_input_from_post

    project, role = require_project_member(db, request, project_id, remember=True)
    body, uploads = await read_body(request)
    if writes_as_proposal(db, request, project, role):
        return send_proposal(db, request, project, "ticket_create", "", body, body, uploads)
    input = ticket_input_from_post(post_from_ticket_input(body))
    try:
        new_key = create_ticket_from_form(db, input, str(project["key_prefix"]), project_id)
    except psycopg.Error:
        raise ApiError(500, "Could not save the ticket.") from None
    _log(db, request, project_id, new_key, "ticket_created")
    if uploads:
        with php_files(uploads) as files:
            try:
                save_uploaded_files(db, new_key, files, attachments_dir())
            except ValueError as e:
                # As on the PHP page, the ticket stays; the files did not.
                return ok({"error": str(e), "key": new_key}, 400)
    return ok({"key": new_key, "notice": "Added " + new_key + "."}, 201)


@router.put("/tickets/{key}", summary="Change a ticket", description=describe(PROPOSE))
async def ticket_update(key: str, request: Request, db: Connection = Db):
    from ...services.tickets import save_ticket_edit, save_uploaded_files, ticket_input_from_post

    ticket, role = _ticket_for(db, request, key, propose=True)
    body, uploads = await read_body(request)
    if writes_as_proposal(db, request, _project_of(db, ticket), role):
        return send_proposal(db, request, _project_of(db, ticket), "ticket_edit", key, body, body, uploads)
    input = ticket_input_from_post(post_from_ticket_input(body))
    try:
        save_ticket_edit(db, key, input)
    except psycopg.Error:
        raise ApiError(500, "Could not save the ticket.") from None
    _log(db, request, coerce.to_int(ticket.get("project_id") or 0), key, "ticket_edited")
    if uploads:
        with php_files(uploads) as files:
            try:
                save_uploaded_files(db, key, files, attachments_dir())
            except ValueError as e:
                # The edit is saved; the files are not. Same shape as create.
                return ok({"error": str(e), "key": key}, 400)
    return ok({"key": key, "notice": "Saved " + key + "."})


@router.delete("/tickets/{key}", summary="Delete a ticket", description=describe(PROPOSE, "Needs ?confirm=1."))
async def ticket_delete(key: str, request: Request, confirm: str = "", db: Connection = Db):
    from ...services.tickets import delete_ticket

    ticket, role = _ticket_for(db, request, key, propose=True)
    if not confirmed(confirm):
        raise ValueError("Tick the box to delete the ticket.")
    if writes_as_proposal(db, request, _project_of(db, ticket), role):
        body, _ = await read_body(request)
        return send_proposal(db, request, _project_of(db, ticket), "ticket_delete", key, {}, body)
    affected = delete_ticket(db, key, attachments_dir())
    _log(db, request, coerce.to_int(ticket.get("project_id") or 0), key, "ticket_deleted", {"affected": affected})
    note = "Deleted " + key + "."
    if affected:
        note += " Removed it from the dependencies of " + ", ".join(affected) + "."
    return ok({"notice": note, "affected": affected})


@router.post("/tickets/{key}/move", summary="Move a ticket in its column", description=describe(OWNER, "{direction: up|down|place, position?} (1-based)."))
async def ticket_move(key: str, request: Request, db: Connection = Db):
    """direction: up, down or place (with position, 1-based)."""
    from ...services.tickets import move_ticket

    _ticket_for(db, request, key, write=True)
    body, _ = await read_body(request)
    position = None
    raw = text(body, "position") if body.get("position") is not None else ""
    if raw != "":
        if re.fullmatch(r"\d{1,4}", raw) is None:
            raise ValueError("Position must be a whole number.")
        position = int(raw)
    move_ticket(db, key, text(body, "direction"), position)
    return ok({"key": key})


@router.post("/tickets/{key}/requeue", summary="Add details to a blocked ticket and queue it again",
             description=describe(MEMBER, "{answer}: optional details for whoever picks it up next, kept on the ticket "
                                          "under their name. A project owner does it, or the member whose agent ran the "
                                          "ticket last (`blocked_for` on the card)."))
async def ticket_requeue(key: str, request: Request, db: Connection = Db):
    from ...services.tickets import blocked_for, requeue_ticket

    ticket, role = _ticket_for(db, request, key)
    body, _ = await read_body(request)
    if role == "member" and str(ticket["status"]) == "need_help":
        who = blocked_for(db, key)
        if who is None or who["id"] != int(user_of(request)["id"]):
            raise ApiError(403, "Only a project owner" + (" or " + who["login"] + ", whose agent ran it," if who else "")
                           + " can answer it.")
    project = _project_of(db, ticket)
    # A member still answers a blocked ticket at once. An owner's token in a shared project writes a proposal:
    # the details go into the next agent's brief.
    if role != "member" and writes_as_proposal(db, request, project, role):
        if str(ticket["status"]) != "need_help":
            raise ValueError("Only a need_help ticket can go back to todo.")
        return send_proposal(db, request, project, "ticket_requeue", key, {"answer": text(body, "answer")}, body)
    requeue_ticket(db, key, text(body, "answer"), str(user_of(request).get("login") or ""))
    _log(db, request, coerce.to_int(ticket.get("project_id") or 0), key, "ticket_requeued", {"answer": text(body, "answer").strip()})
    return ok({"key": key})


@router.post("/tickets/{key}/human-approve", summary="Approve human-in-the-loop gate", description=describe(OWNER,
            "Moves a ticket from Human approval to In review so CI and agent review can run."))
def ticket_human_approve(key: str, request: Request, db: Connection = Db):
    from ...services.jobs import on_pr_state_changed
    from ...services.review import ticket_pr_list
    from ...services.github_sync import pr_state_row
    from ...services.tickets import approve_human_ticket, load_ticket

    require_web_session(request, db)
    ticket, role = _ticket_for(db, request, key, write=True)
    project = _project_of(db, ticket)
    approve_human_ticket(db, key)
    repo = str(project.get("github_repo") or "")
    for url in ticket_pr_list(str(ticket.get("pr_urls") or "")):
        parsed = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)", url.strip(), re.I)
        if parsed and repo.lower() == parsed.group(1).lower():
            row = pr_state_row(db, repo, int(parsed.group(2)))
            if row is not None:
                on_pr_state_changed(db, row)
    saved = load_ticket(db, key)
    _log(db, request, coerce.to_int(ticket.get("project_id") or 0), key, "human_approved", {})
    return ok({"key": key, "status": str(saved["status"]), "notice": key + " is in review, waiting for CI."})


@router.post("/tickets/{key}/human-changes", summary="Ask for changes on a ticket waiting for approval",
             description=describe(OWNER, "Needs a text. Moves a ticket from human approval back to to-do with that "
                                          "text for the next agent. The branch and pull request stay. Same permissions as Approve."))
async def ticket_human_changes(key: str, request: Request, db: Connection = Db):
    from ...services.tickets import ask_human_changes, load_ticket

    require_web_session(request, db)
    ticket, _role = _ticket_for(db, request, key, write=True)
    body, _ = await read_body(request)
    asked = text(body, "text")
    if asked.strip() == "":
        asked = text(body, "answer")
    ask_human_changes(db, key, asked, str(user_of(request).get("login") or ""))
    saved = load_ticket(db, key)
    _log(db, request, coerce.to_int(ticket.get("project_id") or 0), key, "human_changes_requested",
         {"text": asked.strip()})
    return ok({"key": key, "status": str(saved["status"]), "notice": key + " is back in to do."})


@router.post("/tickets/{key}/stop", summary="Stop a running ticket (legacy)", description=describe(OWNER))
def ticket_stop(key: str, request: Request, db: Connection = Db):
    from ...services.tickets import stop_running_ticket

    _ticket_for(db, request, key, write=True)
    stop_running_ticket(db, key)
    return ok({"key": key})


# --- files -------------------------------------------------------------------------------------------

@router.post("/tickets/{key}/files", summary="Attach files to a ticket", description=describe(OWNER, "multipart/form-data, files in \"files\"."))
async def files_upload(key: str, request: Request, db: Connection = Db):
    from ...services.tickets import list_ticket_attachments, save_uploaded_files

    _ticket_for(db, request, key, write=True)
    _, uploads = await read_body(request)
    if not uploads:
        raise ValueError("Choose a file.")
    with php_files(uploads) as files:
        save_uploaded_files(db, key, files, attachments_dir())
    return ok({"files": [attachment_out(f) for f in list_ticket_attachments(db, key)]}, 201)


@router.delete("/files/{file_id}", summary="Delete an attachment", description=describe(OWNER))
def file_remove(file_id: int, request: Request, db: Connection = Db):
    from ...db import fetch_value
    from ...services.tickets import delete_attachment

    ticket_key = fetch_value(db, "SELECT ticket_key FROM attachments WHERE id = :id", {"id": file_id})
    if ticket_key is not None:
        _ticket_for(db, request, str(ticket_key), write=True)
    delete_attachment(db, file_id, attachments_dir())
    return ok({"id": file_id})


# --- log ---------------------------------------------------------------------------------------------

LOG_READ_BYTES = 2 * 1024 * 1024  # the end of a long agent log is what matters


def _log_tail(key: str) -> tuple[str, bool]:
    """The end of the ticket's agent log, and whether earlier output was left out."""
    from ...services.runner import ticket_agent_file

    path = ticket_agent_file(key, "log")
    if not os.path.isfile(path):
        return "", False
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        if size > LOG_READ_BYTES:
            fh.seek(size - LOG_READ_BYTES)
            fh.readline()  # start on a whole line
        return fh.read().decode("utf-8", errors="replace"), size > LOG_READ_BYTES


def ticket_runs(db: Connection, key: str) -> list[dict]:
    """Every job run on the ticket, newest first: who ran it where, how it ended, and why."""

    rows = fetch_all(db, """SELECT r.*, u.login AS login FROM job_runs r LEFT JOIN users u ON u.id = r.user_id
                            WHERE r.ticket_key = :k ORDER BY r.started_at DESC, r.seq DESC""", {"k": key})
    return [{
        "run_id": str(r["id"]), "kind": str(r["kind"]), "login": str(r.get("login") or ""),
        "machine": str(r.get("machine") or ""), "agent": str(r.get("agent") or ""), "model": str(r.get("model") or ""),
        "started_at": str(r.get("started_at") or ""), "ended_at": str(r.get("ended_at") or ""),
        "last_heartbeat": str(r.get("last_heartbeat") or ""), "outcome": str(r.get("outcome") or ""),
        "note": str(r.get("note") or ""),
        "total_tokens": sum(coerce.to_int(r.get(c) or 0) for c in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")),
    } for r in rows]


@router.get("/tickets/{key}/log", summary="A ticket's job runs and agent output",
            description=describe(MEMBER, "runs: every job on the ticket, newest first, with how it ended and why. "
                                         "entries: the agent's output (its words, one line per tool call, trun's notes), "
                                         "the latest 400."))
def ticket_log(key: str, request: Request, db: Connection = Db):
    from ...services.runner import ticket_chat_entries

    ticket, _ = _ticket_for(db, request, key)
    raw, cut = _log_tail(key)
    entries = ticket_chat_entries(raw)
    if cut and (not entries or not entries[0]["text"].startswith("Earlier")):
        entries.insert(0, {"role": "note", "text": "Earlier output is left out. Showing the end of the log."})
    return ok({
        "ticket": {"key": key, "summary": str(ticket["summary"]), "status": str(ticket["status"]),
                   "project_id": coerce.to_int(ticket.get("project_id") or 0),
                   "help_note": str(ticket.get("help_note") or ""),
                   "help_steps": str(ticket.get("help_steps") or "") if str(ticket.get("status") or "") == "need_help" else "",
                   "help_reply": str(ticket.get("help_reply") or "") if str(ticket.get("status") or "") == "need_help" else ""},
        "runs": ticket_runs(db, key),
        "entries": entries,
    })
