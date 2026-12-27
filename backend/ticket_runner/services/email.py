"""Send notification email through Resend.

When RESEND_API_KEY is set, the server emails project owners on new proposals, tickets waiting
for human approval, and tickets that reach done. Without the key, every call is a no-op (as in
local development).
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from ..db import Connection, fetch_all, fetch_one
from ..coerce import trim, to_str
from .users import public_url

RESEND_URL = "https://api.resend.com/emails"


def resend_enabled() -> bool:
    return trim(os.environ.get("RESEND_API_KEY", "")) != ""


def email_from() -> str:
    value = trim(os.environ.get("EMAIL_FROM", ""))
    return value if value != "" else "Ticket Runner <onboarding@resend.dev>"


def _unique_emails(rows: list[dict]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        addr = trim(to_str(row.get("email") or ""))
        if addr == "" or "@" not in addr:
            continue
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(addr)
    return out


def project_owner_addresses(db: Connection, project_id: int) -> list[str]:
    rows = fetch_all(
        db,
        """SELECT u.email FROM project_members m JOIN users u ON u.id = m.user_id
           WHERE m.project_id = :p AND m.status = 'approved' AND m.role = 'owner'""",
        {"p": int(project_id)},
    )
    return _unique_emails(rows)


def _project_name(db: Connection, project_id: int) -> str:
    row = fetch_one(db, "SELECT name FROM projects WHERE id = :id", {"id": int(project_id)})
    return trim(to_str(row.get("name") if row else "")) or "the project"


def _board_ticket_url(project_id: int, ticket_key: str) -> str:
    base = public_url()
    if base == "":
        return ticket_key
    return f"{base}/projects/{int(project_id)}/board#card-{ticket_key}"


def _proposals_url(project_id: int) -> str:
    base = public_url()
    if base == "":
        return f"project {int(project_id)} proposals"
    return f"{base}/projects/{int(project_id)}/proposals"


def send_mail(*, to: list[str], subject: str, text: str, transport: httpx.BaseTransport | None = None) -> None:
    """Deliver one message. Failures are ignored so notifications never break the board."""
    if not resend_enabled():
        return
    recipients = [trim(a) for a in to if trim(a) != "" and "@" in a]
    if not recipients:
        return
    body = {"from": email_from(), "to": recipients, "subject": subject, "text": text}
    key = trim(os.environ.get("RESEND_API_KEY", ""))
    try:
        with httpx.Client(transport=transport, timeout=15.0) as client:
            res = client.post(RESEND_URL, headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                              json=body)
        if res.status_code >= 400:
            return
    except (httpx.HTTPError, ValueError, TypeError):
        return


def notify_proposal_created(db: Connection, project: dict, proposal_id: int, kind: str, target_key: str,
                            proposer_login: str) -> None:
    from .proposals import KIND_LABELS

    project_id = int(project["id"])
    owners = project_owner_addresses(db, project_id)
    if not owners:
        return
    label = KIND_LABELS.get(kind, kind.replace("_", " "))
    target = trim(target_key)
    detail = f"{label} {target}".strip() if target else label
    who = proposer_login or "A member"
    name = _project_name(db, project_id)
    text = (
        f"{who} sent proposal #{proposal_id} on {name}: {detail}.\n\n"
        f"Review it: {_proposals_url(project_id)}\n"
    )
    send_mail(to=owners, subject=f"[{name}] New proposal #{proposal_id}", text=text)


def notify_owner_wait(db: Connection, project_id: int, ticket_key: str, summary: str, note: str) -> None:
    owners = project_owner_addresses(db, project_id)
    if not owners:
        return
    name = _project_name(db, project_id)
    title = trim(summary) or ticket_key
    text = (
        f"{ticket_key} ({title}) on {name} waits for a person to approve on GitHub.\n\n"
        f"{trim(note)}\n\n"
        f"Open: {_board_ticket_url(project_id, ticket_key)}\n"
    )
    send_mail(to=owners, subject=f"[{name}] {ticket_key} needs a GitHub approval", text=text)


def notify_human_approval(db: Connection, project_id: int, ticket_key: str, summary: str) -> None:
    owners = project_owner_addresses(db, project_id)
    if not owners:
        return
    name = _project_name(db, project_id)
    title = trim(summary) or ticket_key
    text = (
        f"{ticket_key} ({title}) on {name} waits for human approval before agent review.\n\n"
        f"Open: {_board_ticket_url(project_id, ticket_key)}\n"
    )
    send_mail(to=owners, subject=f"[{name}] {ticket_key} needs human approval", text=text)


def notify_ticket_done(db: Connection, project_id: int, ticket_key: str, summary: str) -> None:
    owners = project_owner_addresses(db, project_id)
    if not owners:
        return
    name = _project_name(db, project_id)
    title = trim(summary) or ticket_key
    text = (
        f"{ticket_key} ({title}) on {name} is done.\n\n"
        f"Open: {_board_ticket_url(project_id, ticket_key)}\n"
    )
    send_mail(to=owners, subject=f"[{name}] {ticket_key} done", text=text)


def notify_ticket_done_row(db: Connection, ticket: dict[str, Any]) -> None:
    notify_ticket_done(db, int(ticket["project_id"]), str(ticket["ticket_key"]), str(ticket.get("summary") or ""))