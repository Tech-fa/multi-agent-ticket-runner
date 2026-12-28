"""What happened to a ticket, and who did it: proposals and their decisions, and the owners' direct changes.

One row per event in `events` (project_id, ticket_key, user_id, kind, detail JSON, created_at). A ticket's
history is its rows, oldest first. Events with no ticket (a requirement change, an import) keep ticket_key ''.
"""

from __future__ import annotations

import json
from typing import Any

from ..config import now_iso
from ..db import Connection, fetch_all

EVENT_LABELS = {
    "proposal_created": "Proposed a change",
    "proposal_approved": "Approved a proposal",
    "proposal_rejected": "Rejected a proposal",
    "proposal_withdrawn": "Withdrew a proposal",
    "ticket_created": "Created the ticket",
    "ticket_edited": "Edited the ticket",
    "ticket_deleted": "Deleted the ticket",
    "ticket_requeued": "Added details and moved it to to do",
    "requirement_added": "Added a requirement",
    "epic_added": "Added an epic",
    "requirement_edited": "Edited a requirement",
    "requirement_deleted": "Deleted a requirement",
    "import": "Imported a work items file",
    "draft_queued": "Queued a requirement draft",
    "design_requested": "Asked for the design theme",
    "design_skipped": "Skipped the design theme",
    "design_unskipped": "Stopped skipping the design theme",
    "ticket_assigned": "Assigned the ticket",
    "job_claimed": "Took the job",
    "github_token": "Asked for a GitHub token for the job",
    "job_released": "Gave the job back",
    "job_expired": "The job lease expired",
    "job_done": "Opened the pull request for review",
    "job_need_help": "Asked for help",
    "job_draft": "Answered the requirement draft",
    "review_approved": "Approved the pull request",
    "review_changes_requested": "Requested changes",
    "review_merged": "Approved and merged the pull request",
    "ci_passed": "CI passed",
    "ci_failed": "CI failed",
    "ci_none": "No CI checks on the pull request",
    "merged": "The pull request was merged",
    "pr_closed": "The pull request was closed",
    "changes_requested": "Changes were requested on GitHub",
    "ignored_comment": "Ignored comment",
    "not_mergeable": "The pull request has conflicts",
    "job_merged": "Merged the pull request",
    "merge_failed": "Merging failed",
    "merge_not_ready": "Merge retried: GitHub had not settled mergeability",
    "owner_wait": "Waiting for GitHub approval",
    "human_approved": "Approved the work",
    "human_changes_requested": "Asked for changes",
}


def log_event(db: Connection, project_id: int, ticket_key: str, user: dict | None, kind: str,
              detail: dict[str, Any] | None = None) -> None:
    """Record one event. Runs inside the caller's transaction when there is one."""
    db.execute(
        """INSERT INTO events (project_id, ticket_key, user_id, kind, detail, created_at)
         VALUES (:project, :key, :user, :kind, :detail, :now)""",
        {
            "project": int(project_id),
            "key": ticket_key,
            "user": int(user["id"]) if user and user.get("id") is not None else None,
            "kind": kind,
            "detail": json.dumps(detail or {}, ensure_ascii=False, separators=(",", ":")),
            "now": now_iso(),
        },
    )


def event_out(row: dict) -> dict:
    try:
        detail = json.loads(str(row.get("detail") or "{}"))
    except ValueError:
        detail = {}
    kind = str(row["kind"])
    label = EVENT_LABELS.get(kind, kind.replace("_", " "))
    if kind == "ignored_comment":
        login = str((detail if isinstance(detail, dict) else {}).get("login") or "")
        if login:
            label = "Ignored comment from " + login
    return {
        "id": int(row["id"]),
        "project_id": int(row.get("project_id") or 0),
        "ticket_key": str(row.get("ticket_key") or ""),
        "kind": kind,
        "label": label,
        "detail": detail if isinstance(detail, dict) else {},
        "user": None if row.get("user_id") is None else {
            "id": int(row["user_id"]),
            "login": str(row.get("login") or ""),
            "avatar_url": str(row.get("avatar_url") or ""),
        },
        "created_at": str(row.get("created_at") or ""),
    }


def ticket_history(db: Connection, ticket_key: str) -> list[dict]:
    rows = fetch_all(
        db,
        """SELECT e.*, u.login AS login, u.avatar_url AS avatar_url FROM events e LEFT JOIN users u ON u.id = e.user_id
         WHERE e.ticket_key = :key ORDER BY e.id ASC""",
        {"key": ticket_key},
    )
    return [event_out(r) for r in rows]
