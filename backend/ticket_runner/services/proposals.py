"""Proposals: a member's change to a ticket or requirement, stored for a project owner to approve.

A proposal is checked when it is made by running the real change inside a transaction and rolling it back,
so it is refused with exactly the message the direct path gives. Approval re-checks and applies it in one
transaction. Proposals never touch a ticket that is in progress.

Rows live in `change_requests`. Files sent with a ticket create or edit wait in DATA_DIR/proposals/<id>/ and
move into the ticket's attachments on approval.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from typing import Any, Callable

from .. import coerce
from ..config import data_dir, now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock_project, transaction
from ..coerce import get, is_array, to_str, trim, values
from .evidence import text_length
from .events import log_event

KINDS = (
    "ticket_create", "ticket_edit", "ticket_delete", "ticket_requeue",
    "requirement_add", "requirement_edit", "requirement_delete",
    "epic_add",
    "import", "draft_queue", "design_set",
)
KIND_LABELS = {
    "ticket_create": "New ticket",
    "ticket_edit": "Edit ticket",
    "ticket_delete": "Delete ticket",
    "ticket_requeue": "Answer a Needs human ticket",
    "requirement_add": "New requirement",
    "requirement_edit": "Edit requirement",
    "requirement_delete": "Delete requirement",
    "epic_add": "New epic",
    "import": "Import work items",
    "draft_queue": "Queue a requirement draft",
    "design_set": "Set up the design theme",
}
TICKET_TARGETS = ("ticket_edit", "ticket_delete", "ticket_requeue")
REQUIREMENT_TARGETS = ("requirement_edit", "requirement_delete")
TARGET_KINDS = TICKET_TARGETS + REQUIREMENT_TARGETS
FILE_KINDS = ("ticket_create", "ticket_edit")
STATUSES = ("pending", "approved", "rejected", "withdrawn")

IN_PROGRESS = "A ticket that is in progress cannot be changed by a proposal. Try again when it is no longer in progress."
OWNER_ONLY = "Only a project owner can do this."
NOT_FOUND = "That proposal does not exist."

MAX_FILE_BYTES = 8388608
MAX_FILES = 10

# The ticket columns whose change makes an edit proposal stale (not queue_order: reordering is not an edit).
TICKET_VERSION_FIELDS = ("status", "summary", "description", "epic", "phase", "priority", "estimate_days", "max_minutes",
                         "bug_of", "depends_on", "spec", "help_note", "human_approval")

TICKET_FIELDS = (
    ("summary", "Title"), ("description", "Details"), ("bug_of", "Bug in"), ("epic", "Epic"), ("phase", "Phase"),
    ("priority", "Priority"), ("estimate", "Estimate, days"), ("max_minutes", "Time limit, minutes"),
    ("depends_on", "Dependencies"), ("human_approval", "Human approval"), ("goal", "Goal"), ("short_name", "Short name"), ("why", "Why it exists"),
    ("provides", "What it provides"), ("terms", "Terms"), ("scope_in", "In scope"), ("scope_out", "Out of scope"),
    ("deliverables", "Deliverables"), ("tools", "Tools"), ("entities", "Persisted entities"),
    ("decisions", "Decisions already made"), ("looks", "What done looks like"), ("checks", "Human checks"),
    ("dod", "Definition of done"), ("requirements", "Requirements"), ("criteria", "Acceptance criteria"),
    ("metrics", "Metrics"),
)
REQUIREMENT_FIELDS = (("id", "Id"), ("area", "Area"), ("kind", "Type"), ("priority", "Priority"), ("text", "Text"),
                      ("source", "Source"))
EPIC_FIELDS = (("id", "Id"), ("name", "Name"), ("description", "Description"))


class StaleProposal(Exception):
    """The target changed after the proposal was made. Approve again with force after looking at `current`."""

    def __init__(self, current: Any) -> None:
        super().__init__("This proposal is stale: its target changed after it was made. Check the current state, then approve again.")
        self.current = current


class ProposalNotFound(LookupError):
    pass


class ProposalForbidden(PermissionError):
    pass


# --- paths -----------------------------------------------------------------------------------------

def proposals_root() -> str:
    return data_dir() + "/proposals"


def proposal_dir(id: int) -> str:
    return proposals_root() + "/" + str(int(id))


def _attachments_dir() -> str:
    return data_dir() + "/attachments"


def _remove_staged(id: int) -> None:
    shutil.rmtree(proposal_dir(id), ignore_errors=True)


# --- payloads --------------------------------------------------------------------------------------

def normalize_payload(kind: str, payload: Any) -> dict:
    """The stored shape of a payload, the same whether it came from the form, an agent, or an owner's edit."""
    payload = payload if isinstance(payload, dict) else {}
    if kind in ("ticket_create", "ticket_edit"):
        from ..api.forms import post_from_ticket_input
        from .tickets import ticket_input_from_post

        return ticket_input_from_post(post_from_ticket_input(payload))
    if kind == "ticket_requeue":
        return {"answer": to_str(get(payload, "answer", ""))}
    if kind == "requirement_add":
        return {k: _text(payload, k) for k in ("id", "area", "kind", "priority", "text", "source")}
    if kind == "epic_add":
        return {k: _text(payload, k) for k in ("id", "name", "description")}
    if kind == "requirement_edit":
        return {k: _text(payload, k) for k in ("kind", "priority", "text", "source")}
    if kind == "import":
        doc = payload.get("document")
        if not isinstance(doc, dict):
            raise ValueError("Choose a work items JSON file.")
        return {"document": doc}
    if kind == "draft_queue":
        ids = payload.get("ids", [])
        return {"ids": [to_str(i) for i in values(ids)] if is_array(ids) else [], "note": _text(payload, "note")}
    if kind == "design_set":
        from .design import clean_request

        return clean_request(payload)
    return {}


def _text(payload: dict, name: str) -> str:
    value = payload.get(name, "")
    if value is None or value is False:
        return ""
    if value is True:
        return "1"
    if isinstance(value, (str, int, float)):
        return str(value)
    raise ValueError(name + " must be text.")


# --- applying a change -----------------------------------------------------------------------------

def _project_ticket(db: Connection, project_id: int, key: str) -> dict:
    row = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :key", {"key": key})
    if row is None or int(row.get("project_id") or 0) != int(project_id):
        raise ValueError("That ticket does not exist.")
    return row


def _guard_in_progress(db: Connection, project_id: int, kind: str, target: str) -> None:
    if kind in TICKET_TARGETS:
        if _project_ticket(db, project_id, target)["status"] == "in_progress":
            raise ValueError(IN_PROGRESS)


def apply_change(db: Connection, project: dict, kind: str, target: str, payload: dict, attachments: str) -> dict:
    """Run the change with the same service call the owner's direct path makes. Returns what it made.
    The caller holds the transaction."""
    from .drafts import queue_draft
    from .epics import add_epic
    from .reqcatalog import add_requirement, delete_requirement, update_requirement
    from .tickets import create_ticket_from_form, delete_ticket, requeue_ticket, save_ticket_edit
    from .workitems import import_work_items, parse_work_items_json

    project_id = int(project["id"])
    _guard_in_progress(db, project_id, kind, target)
    if kind == "ticket_create":
        return {"key": create_ticket_from_form(db, payload, str(project["key_prefix"]), project_id)}
    if kind == "ticket_edit":
        save_ticket_edit(db, target, payload)
        return {"key": target}
    if kind == "ticket_delete":
        return {"key": target, "affected": delete_ticket(db, target, attachments)}
    if kind == "ticket_requeue":
        requeue_ticket(db, target, to_str(payload.get("answer", "")))
        return {"key": target}
    if kind == "requirement_add":
        return {"id": add_requirement(db, project_id, payload)}
    if kind == "epic_add":
        return {"id": add_epic(db, project_id, payload)}
    if kind == "requirement_edit":
        update_requirement(db, project_id, target, payload)
        return {"id": target}
    if kind == "requirement_delete":
        delete_requirement(db, project_id, target)
        return {"id": target}
    if kind == "import":
        doc = parse_work_items_json(json.dumps(payload.get("document")))
        return {"import": import_work_items(db, doc, project_id)}
    if kind == "draft_queue":
        return {"draft_id": queue_draft(db, project_id, payload.get("ids", []), to_str(payload.get("note", "")))}
    if kind == "design_set":
        from .design import set_design

        return set_design(db, project, payload, log=False)
    raise ValueError("Unknown kind of proposal.")


def _dry_run(db: Connection, fn: Callable[[], Any]) -> Any:
    """Run fn in a transaction and roll it back, whatever happens. Services' own transactions become savepoints."""
    if db.in_transaction:
        raise RuntimeError("A proposal is checked outside any other transaction.")
    db.execute("BEGIN")
    try:
        return fn()
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")


# --- target versions -------------------------------------------------------------------------------

def _hash(value: Any) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def target_version(db: Connection, project_id: int, kind: str, target: str) -> tuple[str, str] | None:
    """(updated_at, content hash) of the target, or None when it does not exist (or the kind has none).
    A requirement has no timestamp: both parts are the hash of its stored JSON."""
    if kind in TICKET_TARGETS:
        row = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :key AND project_id = :p", {"key": target, "p": project_id})
        if row is None:
            return None
        return str(row.get("updated_at") or ""), _hash({f: row.get(f) for f in TICKET_VERSION_FIELDS})
    if kind in REQUIREMENT_TARGETS:
        from .reqcatalog import requirement_catalogue

        entry = requirement_catalogue(db, project_id).get(target)
        if entry is None:
            return None
        digest = _hash(entry)
        return digest, digest
    return None


def is_stale(db: Connection, row: dict) -> bool:
    """True when the target of a pending edit, delete or requeue changed (or went away) since the proposal."""
    kind = str(row["kind"])
    if kind not in TARGET_KINDS:
        return False
    now = target_version(db, int(row["project_id"]), kind, str(row["target_key"]))
    return now is None or now != (str(row.get("base_updated_at") or ""), str(row.get("base_hash") or ""))


def current_state(db: Connection, project_id: int, kind: str, target: str) -> dict | None:
    """The target as it is now, in the shape of the proposal's payload (None when it is gone)."""
    if kind in TICKET_TARGETS:
        from .tickets import ticket_input_from_row

        row = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :key AND project_id = :p", {"key": target, "p": project_id})
        if row is None:
            return None
        return {"key": target, "status": str(row["status"]), "updated_at": str(row.get("updated_at") or ""),
                "help_note": str(row.get("help_note") or ""), "input": ticket_input_from_row(row)}
    if kind in REQUIREMENT_TARGETS:
        from .reqcatalog import requirement_catalogue

        entry = requirement_catalogue(db, project_id).get(target)
        return None if entry is None else {"id": target, **entry}
    return None


# --- making a proposal -----------------------------------------------------------------------------

def _clean_reason(reason: str) -> str:
    reason = trim(to_str(reason).replace("\r\n", "\n"))
    if text_length(reason) > 2000:
        raise ValueError("The reason must be 2000 characters or fewer.")
    return reason


def _clean_from_ticket(db: Connection, project_id: int, from_ticket: str) -> str:
    from_ticket = trim(to_str(from_ticket))
    if from_ticket == "":
        return ""
    if fetch_value(db, "SELECT 1 FROM tickets WHERE ticket_key = :k AND project_id = :p", {"k": from_ticket, "p": project_id}) is None:
        raise ValueError(from_ticket + " is not a ticket in this project.")
    return from_ticket


def _check_files(db: Connection, kind: str, target: str, files: list[tuple[str, str]]) -> list[tuple[str, str, int]]:
    """The attachment rules, checked before anything is stored: (clean name, path, size) per file."""
    from .tickets import attachment_count, clean_filename

    if not files:
        return []
    if kind not in FILE_KINDS:
        raise ValueError("Files can only come with a new ticket or a ticket edit.")
    have = attachment_count(db, target) if kind == "ticket_edit" else 0
    if have + len(files) > MAX_FILES:
        raise ValueError("A ticket can have 10 files.")
    out = []
    for name, path in files:
        filename = clean_filename(name)
        if not os.path.isfile(path):
            raise ValueError("The upload failed.")
        size = os.path.getsize(path)
        if size < 1:
            raise ValueError("The file is empty.")
        if size > MAX_FILE_BYTES:
            raise ValueError("Each file must be 8MB or smaller.")
        out.append((filename, path, size))
    return out


def propose(db: Connection, user: dict, project: dict, kind: str, target_key: str, payload: Any, reason: str = "",
            via: str = "web", from_ticket: str = "", files: list[tuple[str, str]] | None = None) -> dict:
    """Store a change for the owners. It is checked first with the direct path's own rules (and refused with
    its message); nothing on the board changes. files: (original name, path) of uploads, for ticket kinds."""
    if kind not in KINDS:
        raise ValueError("Unknown kind of proposal.")
    project_id = int(project["id"])
    target_key = trim(to_str(target_key))
    if kind in TARGET_KINDS and target_key == "":
        raise ValueError("Say which ticket or requirement the proposal changes.")
    if kind not in TARGET_KINDS:
        target_key = ""
    reason = _clean_reason(reason)
    from_ticket = _clean_from_ticket(db, project_id, from_ticket)
    payload = normalize_payload(kind, payload)
    if kind in TICKET_TARGETS:
        _guard_in_progress(db, project_id, kind, target_key)
    checked_files = _check_files(db, kind, target_key, files or [])
    empty = tempfile.mkdtemp(prefix="ticket-runner-dry-")
    try:
        _dry_run(db, lambda: apply_change(db, project, kind, target_key, payload, empty))
    finally:
        shutil.rmtree(empty, ignore_errors=True)
    version = target_version(db, project_id, kind, target_key) or ("", "")
    now = now_iso()
    stored_files: list[dict] = []
    with transaction(db):
        cur = db.execute(
            """INSERT INTO change_requests (project_id, kind, target_key, payload, base_updated_at, base_hash, files,
                proposed_by_user_id, via, from_ticket, reason, status, created_at, updated_at)
             VALUES (:project, :kind, :target, :payload, :base, :hash, '[]', :user, :via, :from_ticket, :reason, 'pending', :now, :now) RETURNING id""",
            {"project": project_id, "kind": kind, "target": target_key, "payload": _json(payload), "base": version[0],
             "hash": version[1], "user": int(user["id"]), "via": "agent" if via == "agent" else "web",
             "from_ticket": from_ticket, "reason": reason, "now": now},
        )
        id = int(cur.fetchone()["id"])
        try:
            if checked_files:
                directory = proposal_dir(id)
                os.makedirs(directory, mode=0o700, exist_ok=True)
                for n, (filename, path, size) in enumerate(checked_files):
                    shutil.copyfile(path, directory + "/" + str(n))
                    stored_files.append({"filename": filename, "stored": str(n), "size": size})
                db.execute("UPDATE change_requests SET files = :files WHERE id = :id", {"files": _json(stored_files), "id": id})
            log_event(db, project_id, _event_ticket(kind, target_key, from_ticket), user, "proposal_created",
                      {"proposal": id, "kind": kind, "target": target_key, "via": "agent" if via == "agent" else "web"})
        except OSError:
            _remove_staged(id)
            raise RuntimeError("Could not store the file.") from None
        except Exception:
            _remove_staged(id)
            raise
    row = load_proposal(db, id)
    from .email import notify_proposal_created

    notify_proposal_created(db, project, id, kind, target_key, to_str(user.get("login") or ""))
    return row


def _event_ticket(kind: str, target: str, from_ticket: str = "") -> str:
    return target if kind in TICKET_TARGETS else from_ticket


def _json(value: Any) -> str:
    return coerce.json_encode(value, unescaped_slashes=True, unescaped_unicode=True)


# --- reading ---------------------------------------------------------------------------------------

def load_proposal(db: Connection, id: int) -> dict:
    row = fetch_one(db, "SELECT * FROM change_requests WHERE id = :id", {"id": id})
    if row is None:
        raise ProposalNotFound(NOT_FOUND)
    return row


def list_proposals(db: Connection, project_id: int | None, status: str | None = None, user_id: int | None = None) -> list[dict]:
    """Proposals, newest first, as proposal_out() shows them. project_id None means every project."""
    sql = """SELECT c.* FROM change_requests c WHERE 1 = 1"""
    params: dict[str, Any] = {}
    if project_id is not None:
        sql += " AND c.project_id = :project"
        params["project"] = int(project_id)
    if status:
        if status not in STATUSES:
            raise ValueError("Status must be pending, approved, rejected or withdrawn.")
        sql += " AND c.status = :status"
        params["status"] = status
    if user_id is not None:
        sql += " AND c.proposed_by_user_id = :user"
        params["user"] = int(user_id)
    sql += " ORDER BY c.id DESC"
    return [proposal_out(db, row) for row in fetch_all(db, sql, params)]


def pending_count(db: Connection, project_id: int) -> int:
    return int(fetch_value(db, "SELECT COUNT(*) FROM change_requests WHERE project_id = :p AND status = 'pending'",
                           {"p": project_id}) or 0)


def _user_brief(db: Connection, user_id: Any) -> dict | None:
    if user_id is None:
        return None
    row = fetch_one(db, "SELECT id, login, avatar_url FROM users WHERE id = :id", {"id": int(user_id)})
    if row is None:
        return {"id": int(user_id), "login": "", "avatar_url": ""}
    return {"id": int(row["id"]), "login": str(row["login"]), "avatar_url": str(row.get("avatar_url") or "")}


def _decode(text: Any, default: Any) -> Any:
    value = coerce.json_decode(str(text or ""))
    return default if value is None else value


def proposal_out(db: Connection, row: dict) -> dict:
    """A proposal for the API: who, what, why, its state, and for a pending one whether it is stale, the target's
    current state and (for edits) the field-by-field diff."""
    kind = str(row["kind"])
    project_id = int(row["project_id"])
    target = str(row.get("target_key") or "")
    payload = _decode(row.get("payload"), {})
    status = str(row["status"])
    pending = status == "pending"
    current = current_state(db, project_id, kind, target) if pending and kind in TARGET_KINDS else None
    shown_payload = payload
    if kind == "import" and isinstance(payload, dict):
        shown_payload = {"summary": import_brief(payload.get("document"))}
    project_name = fetch_value(db, "SELECT name FROM projects WHERE id = :id", {"id": project_id})
    return {
        "id": int(row["id"]),
        "project_id": project_id,
        "project_name": str(project_name or ""),
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, kind),
        "target_key": target,
        "payload": shown_payload,
        "files": [{"filename": str(f.get("filename") or ""), "size": int(f.get("size") or 0)}
                  for f in _decode(row.get("files"), []) if isinstance(f, dict)],
        "base_updated_at": str(row.get("base_updated_at") or ""),
        "proposer": _user_brief(db, row.get("proposed_by_user_id")),
        "via": str(row.get("via") or "web"),
        "from_ticket": str(row.get("from_ticket") or ""),
        "reason": str(row.get("reason") or ""),
        "status": status,
        "decided_by": _user_brief(db, row.get("decided_by")),
        "decided_at": str(row.get("decided_at") or ""),
        "decision_note": str(row.get("decision_note") or ""),
        "result": _decode(row.get("result"), None),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "stale": pending and is_stale(db, row),
        "current": current,
        "diff": proposal_diff(kind, current, payload) if pending else [],
        "fields": proposal_fields(kind, payload),
        "editable": pending and kind in ("ticket_create", "ticket_edit", "ticket_requeue", "requirement_add", "requirement_edit", "epic_add"),
    }


def import_brief(doc: Any) -> dict:
    from .workitems import requirements_only

    doc = doc if isinstance(doc, dict) else {}
    reqs = doc.get("requirements")
    return {
        "project": to_str(doc.get("project", "")) if isinstance(doc.get("project", ""), (str, int, float)) else "",
        "work_items": len(values(doc.get("work_items", []))) if is_array(doc.get("work_items")) else 0,
        "epics": len(values(doc.get("epics", []))) if is_array(doc.get("epics")) else 0,
        "requirements": len(reqs) if isinstance(reqs, (list, dict)) else 0,
        "requirements_only": requirements_only(doc),
    }


def field_text(value: Any) -> str:
    """A field of a ticket form as text: lists one per line, criteria and metrics rows joined with " | "."""
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict):
                cells = [trim(to_str(v)) for v in item.values()]
                if any(c != "" for c in cells):
                    lines.append(" | ".join(cells))
            else:
                lines.append(to_str(item))
        return "\n".join(lines)
    if value is None:
        return ""
    return to_str(value).replace("\r\n", "\n")


def proposal_diff(kind: str, current: dict | None, payload: Any) -> list[dict]:
    """[{field, label, old, new}] for each field an edit changes, against the target as it is now."""
    if current is None or not isinstance(payload, dict):
        return []
    if kind == "ticket_edit":
        before, labels = current.get("input") or {}, TICKET_FIELDS
    elif kind == "requirement_edit":
        before, labels = current, REQUIREMENT_FIELDS[2:]
    else:
        return []
    out = []
    for field, label in labels:
        old, new = trim(field_text(before.get(field))), trim(field_text(payload.get(field)))
        if old != new:
            out.append({"field": field, "label": label, "old": old, "new": new})
    return out


def proposal_fields(kind: str, payload: Any) -> list[dict]:
    """The filled-in fields of a create, or the answer of a requeue, for showing the whole proposal."""
    if not isinstance(payload, dict):
        return []
    if kind == "ticket_create":
        labels: tuple = TICKET_FIELDS
    elif kind == "requirement_add":
        labels = REQUIREMENT_FIELDS
    elif kind == "epic_add":
        labels = EPIC_FIELDS
    elif kind == "ticket_requeue":
        labels = (("answer", "Answer"),)
    elif kind == "draft_queue":
        labels = (("ids", "Requirements"), ("note", "Note"))
    elif kind == "design_set":
        labels = (("theme", "Starter theme"), ("description", "The look"))
    else:
        return []
    out = []
    for field, label in labels:
        value = trim(field_text(payload.get(field)))
        if value != "":
            out.append({"field": field, "label": label, "value": value})
    return out


# --- deciding --------------------------------------------------------------------------------------

def _require_owner(db: Connection, user: dict, project_id: int) -> None:
    from .members import project_role

    role = project_role(db, user, project_id)
    if role is None:
        raise ProposalNotFound(NOT_FOUND)
    if role not in ("owner", "admin"):
        raise ProposalForbidden(OWNER_ONLY)


def _pending(row: dict) -> None:
    if row["status"] != "pending":
        raise ValueError("This proposal is already " + str(row["status"]) + ".")


def _decide(db: Connection, id: int, status: str, user: dict, note: str, result: Any = None) -> None:
    now = now_iso()
    cur = db.execute(
        """UPDATE change_requests SET status = :status, decided_by = :by, decided_at = :now, decision_note = :note,
            result = :result, updated_at = :now WHERE id = :id AND status = 'pending'""",
        {"status": status, "by": int(user["id"]), "now": now, "note": note,
         "result": "" if result is None else _json(result), "id": id},
    )
    if cur.rowcount != 1:
        raise ValueError("This proposal is no longer pending.")


CHANGE_EVENTS = {
    "ticket_create": "ticket_created", "ticket_edit": "ticket_edited", "ticket_delete": "ticket_deleted",
    "ticket_requeue": "ticket_requeued", "requirement_add": "requirement_added", "requirement_edit": "requirement_edited",
    "requirement_delete": "requirement_deleted", "epic_add": "epic_added", "import": "import", "draft_queue": "draft_queued",
    "design_set": "design_requested",
}


def change_event_ticket(kind: str, target: str, result: dict) -> str:
    if kind in ("ticket_create", "design_set"):
        return to_str(result.get("key", ""))
    return target if kind in TICKET_TARGETS else ""


def approve(db: Connection, owner: dict, id: int, edited_payload: Any = None, note: str = "", force: bool = False) -> dict:
    """Re-check and apply the proposal in one transaction (the owner's edited payload, when given). A stale
    target needs force. Stores the result and the decision. Returns the updated row."""
    from .tickets import store_attachment

    row = load_proposal(db, id)
    project_id = int(row["project_id"])
    _require_owner(db, owner, project_id)
    _pending(row)
    note = _clean_reason(note)
    kind = str(row["kind"])
    target = str(row["target_key"] or "")
    from .projects import project_by_id

    project = project_by_id(db, project_id)
    if project is None:
        raise ValueError("That project does not exist.")
    edited = edited_payload is not None
    payload = normalize_payload(kind, edited_payload if edited else _decode(row["payload"], {}))
    staged = [f for f in _decode(row.get("files"), []) if isinstance(f, dict)]
    stored: list[str] = []
    try:
        with transaction(db):
            # Two owners approving at once: the project's lock, then the proposal is read again and must still be
            # pending, so it is applied once.
            lock_project(db, project_id)
            row = load_proposal(db, id)
            _pending(row)
            _guard_in_progress(db, project_id, kind, target)
            if not force and is_stale(db, row):
                raise StaleProposal(current_state(db, project_id, kind, target))
            result = apply_change(db, project, kind, target, payload, _attachments_dir())
            key = to_str(result.get("key", ""))
            if staged and key != "":
                for f in staged:
                    path = proposal_dir(id) + "/" + to_str(f.get("stored", ""))
                    info = store_attachment(db, key, to_str(f.get("filename", "")), path, _attachments_dir())
                    stored.append(to_str(info["stored_name"]))
                result["files"] = len(stored)
            if edited:
                result["edited"] = True
                db.execute("UPDATE change_requests SET payload = :p WHERE id = :id", {"p": _json(payload), "id": id})
            _decide(db, id, "approved", owner, note, result)
            event_key = change_event_ticket(kind, target, result)
            log_event(db, project_id, event_key or to_str(row.get("from_ticket") or ""), owner, "proposal_approved",
                      {"proposal": id, "kind": kind, "edited": edited})
            log_event(db, project_id, event_key, owner, CHANGE_EVENTS[kind],
                      {"proposal": id, "proposed_by": int(row["proposed_by_user_id"]), **_event_detail(kind, target, result)})
    except Exception:
        for name in stored:
            try:
                os.unlink(_attachments_dir() + "/" + name)
            except OSError:
                pass
        raise
    _remove_staged(id)
    return load_proposal(db, id)


def _event_detail(kind: str, target: str, result: dict) -> dict:
    if kind == "import":
        r = result.get("import") or {}
        reqs = r.get("requirements") or {}
        return {"created": len(r.get("created", [])), "updated": len(r.get("updated", [])),
                "requirements": {k: len(v) for k, v in reqs.items() if isinstance(v, list)}}
    out: dict[str, Any] = {}
    for k in ("key", "id", "draft_id", "affected"):
        if k in result:
            out[k] = result[k]
    if target != "" and "key" not in out and "id" not in out:
        out["target"] = target
    return out


def reject(db: Connection, owner: dict, id: int, note: str = "") -> dict:
    row = load_proposal(db, id)
    _require_owner(db, owner, int(row["project_id"]))
    _pending(row)
    note = _clean_reason(note)
    with transaction(db):
        _decide(db, id, "rejected", owner, note)
        log_event(db, int(row["project_id"]), _event_ticket(str(row["kind"]), str(row["target_key"] or ""), str(row.get("from_ticket") or "")),
                  owner, "proposal_rejected", {"proposal": id, "kind": str(row["kind"]), "note": note})
    _remove_staged(id)
    return load_proposal(db, id)


def withdraw(db: Connection, user: dict, id: int) -> dict:
    row = load_proposal(db, id)
    if int(row["proposed_by_user_id"]) != int(user["id"]):
        from .members import project_role

        if project_role(db, user, int(row["project_id"])) is None:
            raise ProposalNotFound(NOT_FOUND)
        raise ProposalForbidden("Only the person who proposed it can withdraw it.")
    _pending(row)
    with transaction(db):
        _decide(db, id, "withdrawn", user, "")
        log_event(db, int(row["project_id"]), _event_ticket(str(row["kind"]), str(row["target_key"] or ""), str(row.get("from_ticket") or "")),
                  user, "proposal_withdrawn", {"proposal": id, "kind": str(row["kind"])})
    _remove_staged(id)
    return load_proposal(db, id)


def can_see(db: Connection, user: dict, row: dict) -> bool:
    """The proposer, or an owner (or the admin) of its project. Not a proposer who is no longer in a project that
    is hidden."""
    from .members import hidden_from, project_role

    if int(row["proposed_by_user_id"]) == int(user["id"]):
        return int(row["project_id"]) not in hidden_from(db, user)
    return project_role(db, user, int(row["project_id"])) in ("owner", "admin")
