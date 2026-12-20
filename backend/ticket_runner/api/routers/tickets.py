"""The board and every ticket action of index.php, plus chat.php."""

from __future__ import annotations

import os
import re
import psycopg

from fastapi import APIRouter, Request

from ...db import Connection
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
    user_of,
    via_bearer,
)
from ..forms import php_files, post_from_ticket_input, read_body, text
from ..openapi import MEMBER, OWNER, PROPOSE, SIGNED_IN_ERRORS, describe
from .projects import project_out
from .proposals import send_proposal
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


def has_chat(key: str) -> bool:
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


def ticket_out(ticket: dict, *, status_by_key: dict[str, str], files: list[dict], epics: dict,
               req_text: dict[str, str]) -> dict:
    """Everything a card shows. The spec is decoded; links between tickets are keys."""
    from ...services.tickets import estimate_input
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
        "help_note": str(ticket.get("help_note") or ""),
        "evidence": str(ticket.get("evidence") or ""),
        "pr_urls": [u.strip() for u in re.split(r"\r\n|\n|\r", str(ticket.get("pr_urls") or "")) if u.strip() != ""],
        "prs": pr_links(str(ticket.get("pr_urls") or "")),
        "pr_comments": pr_comments(str(ticket.get("pr_comments") or "")),
        "review_first": status == "todo" and coerce.to_int(ticket.get("claim_boost") or 0) > 0,
        "depends_on": ticket_dependencies(ticket),
        "blockers": [{"key": k, "status": v} for k, v in blockers.items()],
        "spec": spec,
        "criteria": criteria,
        "requirements": reqs,
        "files": [attachment_out(f) for f in files],
        "has_chat": has_chat(key),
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

@router.get("/projects/{project_id}/board", summary="The board", description=describe(MEMBER, "Every ticket by column. ?epic= filters."))
def board(project_id: int, request: Request, epic: str = "", db: Connection = Db):
    from ...services.forge import forge_checkout_problem
    from ...services.jobs import board_fields
    from ...services.projects import project_by_id
    from ...services.tickets import attachments_by_ticket, list_tickets, order_column, ticket_columns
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
    columns: dict[str, list[dict]] = {}
    for t in all_tickets:
        if epic_filter != "" and t.get("epic") != epic_filter:
            continue
        columns.setdefault(str(t["status"]), []).append(t)
    files = attachments_by_ticket(db)
    req_text = requirement_text(db, project_id)
    job_fields = board_fields(db, all_tickets)
    out_columns = []
    for status, label in ticket_columns().items():
        cards = order_column(columns.get(status, []), status)
        out_cards = []
        for i, t in enumerate(cards):
            card = ticket_out(t, status_by_key=status_by_key, files=files.get(str(t["ticket_key"]), []), epics=epics,
                              req_text=req_text)
            card.update(job_fields.get(str(t["ticket_key"]), {}))
            boosted = coerce.to_int(t.get("claim_boost") or 0) > 0
            prev = cards[i - 1] if i > 0 else None
            nxt = cards[i + 1] if i + 1 < len(cards) else None
            card["position"] = i + 1
            card["movable"] = status != "in_progress" and epic_filter == ""
            card["can_move_up"] = not (prev is None or (status == "todo" and not boosted and coerce.to_int(prev.get("claim_boost") or 0) > 0))
            card["can_move_down"] = not (nxt is None or (status == "todo" and boosted and coerce.to_int(nxt.get("claim_boost") or 0) == 0))
            out_cards.append(card)
        out_columns.append({"status": status, "label": label, "count": len(out_cards), "tickets": out_cards})
    # The directory fields are for a checkout on the server (legacy): a GitHub project never uses them.
    on_github = str(project.get("github_repo") or "") != ""
    problems = []
    for field, label in (("directory", "project directory"), ("cypress_directory", "Cypress tests directory")):
        value = "" if on_github else str(project.get(field) or "")
        problem = forge_checkout_problem(value) if value != "" else ""
        if problem != "":
            problems.append({"field": field, "label": label, "problem": problem,
                             "message": "Pull requests cannot be opened: the " + label + " " + problem + "."})
    return ok({
        "project": project_out(project, role),
        "role": role,
        "can_edit": role in ("owner", "admin"),
        "can_propose": role == "member",
        "pending_proposals": _pending(db, project_id) if role in ("owner", "admin") else None,
        "runner_error": runner_error,
        "directory_missing": not on_github and str(project.get("directory") or "") == "",
        "checkout_problems": problems,
        "epic_filter": epic_filter,
        "epics": [
            {"id": eid, "name": str(e["name"]), "description": str(e.get("description") or ""), "hue": chrome_hue(eid),
             "done": progress.get(eid, {}).get("done", 0), "total": progress.get(eid, {}).get("total", 0)}
            for eid, e in epics.items()
        ],
        "columns": out_columns,
        "total": len(all_tickets),
        "requirements": req_text,
        "glossary": glossary(db, project_id),
    })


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
    if role == "member":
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
    if role == "member":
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
    if role == "member":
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


@router.post("/tickets/{key}/requeue", summary="Answer a blocked ticket and queue it again", description=describe(PROPOSE, "{answer}"))
async def ticket_requeue(key: str, request: Request, db: Connection = Db):
    from ...services.tickets import requeue_ticket

    ticket, role = _ticket_for(db, request, key, propose=True)
    body, _ = await read_body(request)
    if role == "member":
        return send_proposal(db, request, _project_of(db, ticket), "ticket_requeue", key, {"answer": text(body, "answer")}, body)
    requeue_ticket(db, key, text(body, "answer"))
    _log(db, request, coerce.to_int(ticket.get("project_id") or 0), key, "ticket_requeued", {"answer": text(body, "answer").strip()})
    return ok({"key": key})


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


# --- chat --------------------------------------------------------------------------------------------

@router.get("/tickets/{key}/chat", summary="A ticket's agent chat log", description=describe(MEMBER))
def ticket_chat(key: str, request: Request, db: Connection = Db):
    from ...services.runner import ticket_agent_file, ticket_chat_entries

    ticket, _ = _ticket_for(db, request, key)
    path = ticket_agent_file(key, "log")
    raw = ""
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    return ok({
        "ticket": {"key": key, "summary": str(ticket["summary"]), "status": str(ticket["status"]),
                   "project_id": coerce.to_int(ticket.get("project_id") or 0)},
        "entries": ticket_chat_entries(raw),
    })
