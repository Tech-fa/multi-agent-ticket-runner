"""requirements.php: the catalogue with coverage and filters, its CRUD, and the agent drafts."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request

from ... import php
from ..deps import SIGNED_IN, Db, ok, reconcile, require_project_member, require_project_owner, user_of, via_bearer
from ..forms import read_body, text
from .proposals import send_proposal

router = APIRouter(prefix="/api/projects", tags=["requirements"], dependencies=SIGNED_IN)

STATES = {
    "none": "No ticket",
    "todo": "Not started",
    "in_progress": "In progress",
    "in_review": "In review",
    "done": "Done",
}
DRAFT_STATES = {
    "queued": "Queued",
    "running": "Agent working",
    "ready": "Ready for review",
    "failed": "Failed",
    "accepted": "Accepted",
    "discarded": "Discarded",
}


def draft_out(draft: dict) -> dict:
    from ...services.drafts import draft_requirement_ids

    status = str(draft["status"])
    result = php.json_decode(str(draft.get("result") or ""))
    plan = result.get("plan") if isinstance(result, dict) and isinstance(result.get("plan"), dict) else None
    return {
        "id": int(draft["id"]),
        "status": status,
        "status_label": DRAFT_STATES.get(status, status),
        "requirement_ids": draft_requirement_ids(draft),
        "note": str(draft.get("note") or ""),
        "error": str(draft.get("error") or ""),
        "created_at": str(draft.get("created_at") or ""),
        "created_keys": [k for k in str(draft.get("created_keys") or "").split(",") if k != ""],
        "plan": plan if status in ("ready", "accepted") else None,
        "can_accept": status == "ready",
        "can_retry": status == "failed",
        "can_discard": status in ("ready", "failed", "queued"),
    }


@router.get("/{project_id}/requirements")
def requirements_page(project_id: int, request: Request, state: str = "", kind: str = "", db: sqlite3.Connection = Db):
    from ...services.drafts import list_drafts, open_draft_requirement_ids
    from ...services.projects import project_runner_on
    from ...services.reqcatalog import requirement_catalogue, requirement_kinds, requirement_priorities
    from ...services.workitems import requirement_coverage

    project, role = require_project_member(db, request, project_id, remember=True)
    reconcile(db)  # A start failure shows on the board. This page still lists the catalogue.
    catalogue = requirement_catalogue(db, project_id)
    rows = db.execute("SELECT ticket_key, status, spec FROM tickets WHERE project_id = :project", {"project": project_id}).fetchall()
    coverage = requirement_coverage(catalogue, rows)
    drafts = list_drafts(db, project_id)
    in_draft = set(open_draft_requirement_ids(db, project_id))
    from ...services.runner import runner_alive

    runner_on = project_runner_on(project) and runner_alive()
    has_directory = str(project.get("directory") or "").strip() != ""

    counts = {k: 0 for k in STATES}
    unproved = 0
    kinds_present: dict[str, bool] = {}
    out_rows = []
    for rid, row in coverage.items():
        counts[row["state"]] = counts.get(row["state"], 0) + 1
        is_unproved = row["tickets"] != [] and all(t["criteria"] == [] for t in row["tickets"])
        unproved += 1 if is_unproved else 0
        req = row["requirement"]
        if str(req.get("kind") or "") != "":
            kinds_present[str(req["kind"])] = True
        if kind != "" and str(req.get("kind") or "") != kind:
            continue
        if state == "unproved":
            if not is_unproved:
                continue
        elif state != "" and row["state"] != state:
            continue
        in_catalogue = rid in catalogue
        out_rows.append({
            "id": rid,
            "requirement": req,
            "in_catalogue": in_catalogue,
            "in_draft": rid in in_draft,
            "tickets": row["tickets"],
            "state": row["state"],
            "state_label": STATES.get(row["state"], row["state"]),
            "unproved": is_unproved,
            "can_delete": in_catalogue and row["tickets"] == [] and rid not in in_draft,
        })
    open_drafts = any(d["status"] in ("queued", "running") for d in drafts)
    return ok({
        "project_id": project_id,
        "kinds": requirement_kinds(),
        "priorities": requirement_priorities(),
        "states": STATES,
        "counts": counts,
        "unproved": unproved,
        "total": len(coverage),
        "filter": {"state": state, "kind": kind},
        "kinds_present": list(kinds_present),
        "rows": out_rows,
        "drafts": [draft_out(d) for d in drafts],
        "runner_on": runner_on,
        "stopped_with_open_drafts": open_drafts and not runner_on,
        "has_directory": has_directory,
        "role": role,
        "can_edit": role in ("owner", "admin"),
        "can_propose": role == "member",
    })


def _log(db: sqlite3.Connection, request: Request, project_id: int, kind: str, detail: dict) -> None:
    from ...services.events import log_event

    log_event(db, project_id, "", user_of(request), kind, {**detail, "via": "agent" if via_bearer(request) else "web"})


@router.post("/{project_id}/requirements")
async def requirement_add(project_id: int, request: Request, db: sqlite3.Connection = Db):
    """kind, priority, area, id (empty = next free), text, source."""
    from ...services.reqcatalog import add_requirement

    project, role = require_project_member(db, request, project_id)
    body, _ = await read_body(request)
    fields = {k: text(body, k) for k in ("id", "area", "kind", "priority", "text", "source")}
    if role == "member":
        return send_proposal(db, request, project, "requirement_add", "", fields, body)
    new = add_requirement(db, project_id, fields)
    _log(db, request, project_id, "requirement_added", {"id": new})
    return ok({"id": new, "notice": "Added " + new + "."}, 201)


@router.put("/{project_id}/requirements/{rid}")
async def requirement_update(project_id: int, rid: str, request: Request, db: sqlite3.Connection = Db):
    from ...services.reqcatalog import update_requirement

    project, role = require_project_member(db, request, project_id)
    rid = php.upper(php.trim(rid))
    body, _ = await read_body(request)
    fields = {k: text(body, k) for k in ("kind", "priority", "text", "source")}
    if role == "member":
        return send_proposal(db, request, project, "requirement_edit", rid, fields, body)
    update_requirement(db, project_id, rid, fields)
    _log(db, request, project_id, "requirement_edited", {"id": rid})
    return ok({"id": rid, "notice": "Saved " + rid + "."})


@router.delete("/{project_id}/requirements/{rid}")
async def requirement_delete(project_id: int, rid: str, request: Request, db: sqlite3.Connection = Db):
    from ...services.reqcatalog import delete_requirement

    project, role = require_project_member(db, request, project_id)
    rid = php.upper(php.trim(rid))
    if role == "member":
        body, _ = await read_body(request)
        return send_proposal(db, request, project, "requirement_delete", rid, {}, body)
    delete_requirement(db, project_id, rid)
    _log(db, request, project_id, "requirement_deleted", {"id": rid})
    return ok({"id": rid, "notice": "Deleted " + rid + "."})


# --- drafts ------------------------------------------------------------------------------------------

@router.post("/{project_id}/drafts")
async def draft_queue(project_id: int, request: Request, db: sqlite3.Connection = Db):
    """ids: the ticked requirement ids; note: optional."""
    from ...services.drafts import queue_draft

    project, role = require_project_member(db, request, project_id)
    body, _ = await read_body(request)
    if role == "member":
        return send_proposal(db, request, project, "draft_queue", "", {"ids": body.get("ids", []), "note": text(body, "note")}, body)
    queued = queue_draft(db, project_id, body.get("ids", []), text(body, "note"))
    _log(db, request, project_id, "draft_queued", {"draft_id": queued})
    return ok({"id": queued, "notice": "Draft " + str(queued) + " is queued. The runner starts the agent on its next check."}, 201)


@router.post("/{project_id}/drafts/{draft_id}/accept")
def draft_accept(project_id: int, draft_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.drafts import accept_draft

    require_project_owner(db, request, project_id)
    created = accept_draft(db, draft_id, project_id)
    notice = "Draft " + str(draft_id) + " accepted."
    if created:
        notice += " Added " + ", ".join(created) + " to the board as to do."
    return ok({"id": draft_id, "created": created, "notice": notice})


@router.post("/{project_id}/drafts/{draft_id}/discard")
def draft_discard(project_id: int, draft_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.drafts import discard_draft

    require_project_owner(db, request, project_id)
    discard_draft(db, draft_id, project_id)
    return ok({"id": draft_id, "notice": "Draft " + str(draft_id) + " discarded."})


@router.post("/{project_id}/drafts/{draft_id}/retry")
def draft_retry(project_id: int, draft_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.drafts import retry_draft

    require_project_owner(db, request, project_id)
    retry_draft(db, draft_id, project_id)
    return ok({"id": draft_id, "notice": "Draft " + str(draft_id) + " is queued again."})
