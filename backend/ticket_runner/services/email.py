"""Send notification email through Resend.

When RESEND_API_KEY is set, the server emails project owners on new proposals, tickets waiting
for human approval, tickets that reach done, join requests, a ticket that needs a person, and a
pile of tickets that need human, and emails admins when someone signs in for the first time.
Without the key, every call is a no-op (as in local development). A send that fails is written
to the log without the text or the key.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

from ..db import Connection, fetch_all, fetch_one
from ..coerce import trim, to_str
from .users import public_url

RESEND_URL = "https://api.resend.com/emails"
BLOCKED_ALERT_ABOVE = 5
BLOCKED_LIST_MAX = 20
SUBJECT_MAX = 100
NOTE_MAX = 500
JOIN_EMAIL_HOURS = 24
BLOCKED_EMAIL_HOURS = 24

log = logging.getLogger("ticket_runner.email")

_mail_lock = threading.Lock()
_mail_threads: list[threading.Thread] = []


def resend_enabled() -> bool:
    return trim(os.environ.get("RESEND_API_KEY", "")) != ""


def email_from() -> str:
    value = trim(os.environ.get("EMAIL_FROM", ""))
    return value if value != "" else "Ticket Runner <onboarding@resend.dev>"


def mail_subject(text: str) -> str:
    """A subject with line breaks removed, cut at 100 characters."""
    cleaned = trim(to_str(text).replace("\r", " ").replace("\n", " "))
    return cleaned[:SUBJECT_MAX]


def clip_text(text: str, limit: int = NOTE_MAX) -> str:
    value = to_str(text)
    return value if len(value) <= limit else value[:limit]


def first_line(text: str) -> str:
    value = to_str(text).replace("\r\n", "\n").replace("\r", "\n")
    return clip_text(value.split("\n", 1)[0])


def notification_address(user: dict | None) -> str:
    """The address mail goes to: the confirmed notification email, else the public GitHub email."""
    if not user:
        return ""
    custom = trim(to_str(user.get("notify_email") or ""))
    if custom != "" and "@" in custom:
        return custom
    github = trim(to_str(user.get("email") or ""))
    if github != "" and "@" in github:
        return github
    return ""


def _unique_emails(rows: list[dict]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        addr = notification_address(row)
        if addr == "":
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
        """SELECT u.email, u.notify_email FROM project_members m JOIN users u ON u.id = m.user_id
           WHERE m.project_id = :p AND m.status = 'approved' AND m.role = 'owner'""",
        {"p": int(project_id)},
    )
    return _unique_emails(rows)


def admin_addresses(db: Connection) -> list[str]:
    rows = fetch_all(db, "SELECT email, notify_email FROM users WHERE role = 'admin'")
    return _unique_emails(rows)


def _project_name(db: Connection, project_id: int) -> str:
    row = fetch_one(db, "SELECT name FROM projects WHERE id = :id", {"id": int(project_id)})
    return trim(to_str(row.get("name") if row else "")) or "the project"


def _board_ticket_url(project_id: int, ticket_key: str) -> str:
    base = public_url()
    if base == "":
        return ticket_key
    return f"{base}/projects/{int(project_id)}/board#card-{ticket_key}"


def _board_url(project_id: int) -> str:
    base = public_url()
    if base == "":
        return f"project {int(project_id)} board"
    return f"{base}/projects/{int(project_id)}/board"


def _proposals_url(project_id: int) -> str:
    base = public_url()
    if base == "":
        return f"project {int(project_id)} proposals"
    return f"{base}/projects/{int(project_id)}/proposals"


def _join_requests_url(project_id: int) -> str:
    base = public_url()
    if base == "":
        return f"project {int(project_id)} join requests"
    return f"{base}/projects/{int(project_id)}/settings/members"


def _github_profile_url(login: str) -> str:
    return "https://github.com/" + trim(login)


def _parse_iso(value: str) -> datetime | None:
    text = trim(to_str(value))
    if text == "":
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _within_hours(value: str, hours: float, now: datetime | None = None) -> bool:
    stamp = _parse_iso(value)
    if stamp is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current - stamp < timedelta(hours=hours)


def send_mail(*, to: list[str], subject: str, text: str, transport: httpx.BaseTransport | None = None) -> None:
    """Deliver one message. Failures are logged without the text or the API key."""
    if not resend_enabled():
        return
    recipients = [trim(a) for a in to if trim(a) != "" and "@" in a]
    if not recipients:
        return
    body = {"from": email_from(), "to": recipients, "subject": mail_subject(subject), "text": text}
    key = trim(os.environ.get("RESEND_API_KEY", ""))
    try:
        with httpx.Client(transport=transport, timeout=15.0) as client:
            res = client.post(RESEND_URL, headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                              json=body)
        if res.status_code >= 400:
            log.warning("email send failed: HTTP %s", res.status_code)
            return
    except (httpx.HTTPError, ValueError, TypeError) as e:
        log.warning("email send failed: %s", type(e).__name__)
        return


def enqueue_mail(*, to: list[str], subject: str, text: str, transport: httpx.BaseTransport | None = None) -> None:
    """Send in the background so a slow Resend cannot delay sign-in, a join request, or the worker tick."""
    def run() -> None:
        try:
            send_mail(to=to, subject=subject, text=text, transport=transport)
        except Exception as e:  # noqa: BLE001 - a mail thread must never take the process down
            log.warning("email send failed: %s", type(e).__name__)

    thread = threading.Thread(target=run, daemon=True, name="ticket-runner-mail")
    thread.start()
    with _mail_lock:
        _mail_threads.append(thread)
        # Production never calls flush_mail: drop finished threads so the list cannot grow without bound.
        _mail_threads[:] = [t for t in _mail_threads if t.is_alive() or t is thread]


def flush_mail(timeout: float = 20.0) -> None:
    """Wait for background sends. Tests call this; the running server does not."""
    with _mail_lock:
        threads = list(_mail_threads)
        _mail_threads.clear()
    for thread in threads:
        thread.join(timeout)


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
    from .human_need import KIND_APPROVE_GITHUB, email_lines

    lines = [
        f"{ticket_key} ({title}) on {name} needs a person.",
        "",
        *email_lines(KIND_APPROVE_GITHUB),
        "",
    ]
    if trim(note) != "":
        lines.append(trim(note))
        lines.append("")
    lines.append(f"Open: {_board_ticket_url(project_id, ticket_key)}")
    text = "\n".join(lines) + "\n"
    send_mail(to=owners, subject=f"[{name}] {ticket_key} needs a GitHub approval", text=text)


def notify_human_approval(db: Connection, project_id: int, ticket_key: str, summary: str) -> None:
    owners = project_owner_addresses(db, project_id)
    if not owners:
        return
    name = _project_name(db, project_id)
    title = trim(summary) or ticket_key
    from .human_need import KIND_APPROVE_WORK, email_lines

    text = (
        f"{ticket_key} ({title}) on {name} needs a person.\n\n"
        + "\n".join(email_lines(KIND_APPROVE_WORK))
        + f"\n\nOpen: {_board_ticket_url(project_id, ticket_key)}\n"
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


def _need_help_recipients(db: Connection, project_id: int, ticket_key: str) -> list[str]:
    """The person whose agent ran the ticket last, if still in the project, plus every owner. One address each."""
    from .members import membership
    from .tickets import blocked_for

    rows: list[dict] = []
    who = blocked_for(db, ticket_key)
    if who is not None:
        member = membership(db, int(project_id), int(who["id"]))
        if member is not None and str(member.get("status") or "") == "approved":
            user = fetch_one(db, "SELECT email, notify_email FROM users WHERE id = :id", {"id": int(who["id"])})
            if user:
                rows.append(user)
    owners = fetch_all(
        db,
        """SELECT u.email, u.notify_email FROM project_members m JOIN users u ON u.id = m.user_id
           WHERE m.project_id = :p AND m.status = 'approved' AND m.role = 'owner'""",
        {"p": int(project_id)},
    )
    rows.extend(owners)
    return _unique_emails(rows)


def notify_ticket_need_help(db: Connection, ticket_key: str) -> None:
    """Email the responsible person and every owner when a ticket becomes need_help. One email each."""
    from .log_scrub import scrub_shared
    from .need_help import blocking_line

    ticket = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": ticket_key})
    if ticket is None or str(ticket.get("status") or "") != "need_help":
        return
    project_id = int(ticket["project_id"])
    recipients = _need_help_recipients(db, project_id, ticket_key)
    if not recipients:
        return
    name = _project_name(db, project_id)
    title = trim(to_str(ticket.get("summary") or "")) or ticket_key
    steps = scrub_shared(trim(to_str(ticket.get("help_steps") or "")))
    note = scrub_shared(trim(to_str(ticket.get("help_note") or "")))
    blocking = blocking_line(steps, note)
    from .human_need import KIND_FIX_PROBLEM, email_lines

    lines = [
        f"{ticket_key} ({title}) on {name} needs human.",
        "",
        *email_lines(KIND_FIX_PROBLEM),
        "",
    ]
    if blocking != "":
        lines.append("What is blocking:")
        lines.append(blocking)
        lines.append("")
    shown_steps = steps if steps != "" else note
    if shown_steps != "":
        lines.append("What you need to do:")
        lines.append(shown_steps)
        lines.append("")
    lines.append(f"Open: {_board_ticket_url(project_id, ticket_key)}")
    text = "\n".join(lines) + "\n"
    subject = f"[{name}] {ticket_key} needs human"
    for addr in recipients:
        enqueue_mail(to=[addr], subject=subject, text=text)


def notify_ticket_help_ready(db: Connection, ticket_key: str) -> None:
    """Email the same people as the Needs human mail, once, when a waiting ticket may be ready to continue."""
    from .need_help import help_ready_out

    ticket = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": ticket_key})
    if ticket is None or str(ticket.get("status") or "") != "need_help":
        return
    ready = help_ready_out(ticket)
    if ready is None:
        return
    project_id = int(ticket["project_id"])
    recipients = _need_help_recipients(db, project_id, ticket_key)
    if not recipients:
        return
    name = _project_name(db, project_id)
    title = trim(to_str(ticket.get("summary") or "")) or ticket_key
    lines = [
        f"{ticket_key} ({title}) on {name} may be ready to continue.",
        "",
        "What changed:",
        ready["summary"] + ((" at " + ready["at"]) if ready["at"] else ""),
        "",
        "The board only suggests this. Move the ticket to to-do if the cause is fixed.",
        "",
        f"Open: {_board_ticket_url(project_id, ticket_key)}",
    ]
    text = "\n".join(lines) + "\n"
    subject = f"[{name}] {ticket_key} may be ready to continue"
    for addr in recipients:
        enqueue_mail(to=[addr], subject=subject, text=text)


def notify_new_sign_in(db: Connection, user: dict) -> None:
    """Email every admin when upsert_github_user inserts a user. Skip the new person."""
    login = trim(to_str(user.get("login") or ""))
    name = trim(to_str(user.get("name") or ""))
    when = trim(to_str(user.get("created_at") or user.get("last_login_at") or ""))
    mine = notification_address(user).lower()
    recipients = [addr for addr in admin_addresses(db) if addr.lower() != mine]
    if not recipients:
        return
    display = name if name != "" and name != login else login
    text = (
        f"{login} signed in for the first time.\n"
        f"Name: {display}\n"
        f"Time: {when}\n"
        f"GitHub: {_github_profile_url(login)}\n\n"
        f"They have no project yet unless they join one.\n"
    )
    enqueue_mail(to=recipients, subject=f"[Ticket runner] New sign-in: {login}", text=text)


def notify_join_request(db: Connection, user: dict, project_id: int, note: str, membership: dict) -> None:
    """Email the project's owners after a join request is saved. Fall back to admins when owners have no address."""
    last = trim(to_str(membership.get("join_notified_at") or ""))
    if _within_hours(last, JOIN_EMAIL_HOURS):
        return
    owners = project_owner_addresses(db, project_id)
    fallback = False
    recipients = owners
    if not recipients:
        recipients = admin_addresses(db)
        fallback = True
    if not recipients:
        return
    login = trim(to_str(user.get("login") or ""))
    name = _project_name(db, project_id)
    who = login or "Someone"
    body_note = clip_text(trim(note))
    lines = [f"{who} asks to join {name}."]
    if body_note != "":
        lines.append("")
        lines.append(body_note)
    lines.append("")
    lines.append(f"Accept or refuse: {_join_requests_url(project_id)}")
    if fallback:
        lines.append("")
        lines.append("This project's owners have no email address, so this was sent to the admins.")
    from ..config import now_iso

    db.execute("UPDATE project_members SET join_notified_at = :now WHERE id = :id",
               {"now": now_iso(), "id": int(membership["id"])})
    enqueue_mail(to=recipients, subject=f"[{name}] {login} asks to join", text="\n".join(lines) + "\n")


def notify_invitation(db: Connection, person: dict, inviter: dict, project_id: int, invitation_id: int) -> None:
    """Email a person who has an account that they are invited. One per person and project in 24 hours, so inviting,
    cancelling and inviting again does not fill their inbox."""
    to = notification_address(person)
    if to == "":
        return
    earlier = fetch_one(db, """SELECT MAX(notified_at) AS at FROM project_invitations
                               WHERE project_id = :p AND github_id = :g""",
                        {"p": int(project_id), "g": int(person["github_id"])})
    if _within_hours(trim(to_str((earlier or {}).get("at") or "")), JOIN_EMAIL_HOURS):
        return
    from ..config import now_iso

    db.execute("UPDATE project_invitations SET notified_at = :now WHERE id = :id",
               {"now": now_iso(), "id": int(invitation_id)})
    name = _project_name(db, project_id)
    who = trim(to_str(inviter.get("login") or "")) or "An owner"
    base = public_url()
    where = f"{base}/join" if base != "" else "Your projects"
    text = (
        f"{who} invites you to {name}. You become a member only if you accept.\n\n"
        f"Accept or decline: {where}\n"
    )
    enqueue_mail(to=[to], subject=f"[{name}] {who} invites you", text=text)


def notify_confirm_email(to: str, token: str) -> None:
    base = public_url()
    link = (base + "/api/profile/email/confirm?token=" + quote(token, safe="")) if base != "" else ("token " + token)
    text = (
        "Confirm this address for Ticket runner notifications.\n\n"
        f"Open this link within 24 hours:\n{link}\n\n"
        "If you did not ask for this, ignore the message.\n"
    )
    enqueue_mail(to=[to], subject="[Ticket runner] Confirm your email", text=text)


def _blocked_rows(db: Connection, project_id: int) -> list[dict]:
    return fetch_all(
        db,
        """SELECT ticket_key, summary, help_note, updated_at FROM tickets
           WHERE project_id = :p AND status = 'need_help'
           ORDER BY updated_at ASC, ticket_key ASC""",
        {"p": int(project_id)},
    )


def _blocked_body(project_id: int, name: str, rows: list[dict]) -> str:
    n = len(rows)
    lines = [f"{n} tickets on {name} need human.", ""]
    shown = rows[:BLOCKED_LIST_MAX]
    for row in shown:
        key = str(row.get("ticket_key") or "")
        summary = trim(to_str(row.get("summary") or "")) or key
        asked = first_line(to_str(row.get("help_note") or ""))
        since = trim(to_str(row.get("updated_at") or ""))
        lines.append(f"{key}: {clip_text(summary)}")
        if asked != "":
            lines.append(asked)
        if since != "":
            lines.append("Since " + since)
        lines.append("")
    extra = n - len(shown)
    if extra > 0:
        lines.append(f"and {extra} more")
        lines.append("")
    lines.append(f"Open the board: {_board_url(project_id)}")
    return "\n".join(lines) + "\n"


def tick_blocked_alerts(db: Connection, now: datetime | None = None) -> str:
    """Count blocked tickets per project. Email owners once when the count goes above BLOCKED_ALERT_ABOVE."""
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    current = now or datetime.now(timezone.utc)
    projects = fetch_all(db, "SELECT id, name FROM projects ORDER BY id")
    sent = 0
    for project in projects:
        project_id = int(project["id"])
        rows = _blocked_rows(db, project_id)
        count = len(rows)
        alert = fetch_one(db, "SELECT * FROM blocked_alerts WHERE project_id = :p", {"p": project_id})
        armed = True if alert is None else int(alert.get("armed") or 0) == 1
        last = "" if alert is None else trim(to_str(alert.get("sent_at") or ""))
        if count <= BLOCKED_ALERT_ABOVE:
            if alert is not None and not armed:
                db.execute("UPDATE blocked_alerts SET armed = 1 WHERE project_id = :p", {"p": project_id})
            continue
        if not armed:
            continue
        if _within_hours(last, BLOCKED_EMAIL_HOURS, current):
            # This rise is consumed: no other email until the count is 5 or lower again.
            if alert is not None:
                db.execute("UPDATE blocked_alerts SET armed = 0 WHERE project_id = :p", {"p": project_id})
            continue
        owners = project_owner_addresses(db, project_id)
        if not owners:
            continue
        name = trim(to_str(project.get("name") or "")) or "the project"
        if alert is None:
            db.execute("INSERT INTO blocked_alerts (project_id, sent_at, armed) VALUES (:p, :t, 0)",
                       {"p": project_id, "t": stamp})
        else:
            db.execute("UPDATE blocked_alerts SET sent_at = :t, armed = 0 WHERE project_id = :p",
                       {"t": stamp, "p": project_id})
        enqueue_mail(to=owners, subject=f"[{name}] {count} tickets need human",
                     text=_blocked_body(project_id, name, rows))
        sent += 1
    return "" if sent == 0 else (str(sent) + " blocked-ticket email" + ("s" if sent != 1 else ""))
