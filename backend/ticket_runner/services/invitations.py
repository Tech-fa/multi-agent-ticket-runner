"""Invitations to a project: an owner (or the admin) invites a GitHub account, and that account accepts or declines.

An invitation belongs to the account's numeric GitHub id, looked up when it is sent. The username is only shown:
someone who later takes the same username does not get the invitation, and a renamed account keeps it. The person
does not need a user row yet; the invitation is there when they first sign in.

An open invitation gives nothing but its own line on "Your projects". It is used once: accepting, declining and
cancelling all close it. An approved member never has an open one (services/members.py closes it), so an old
invitation cannot bring back someone who left or was removed.
"""

from __future__ import annotations

import re

from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock, transaction
from .members import membership
from .users import admin_logins, is_admin, may_sign_in

LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
NOT_OPEN = "That invitation is not open."


class InvitationNotFound(LookupError):
    """No open invitation with that id for this person or project. One answer for every reason."""

    def __init__(self) -> None:
        super().__init__(NOT_OPEN)


def clean_login(value: str) -> str:
    login = (value or "").strip().lstrip("@")
    if LOGIN_RE.fullmatch(login) is None:
        raise ValueError("Enter a GitHub username.")
    return login


def not_allowed_notice(login: str) -> str:
    return (login + " is not on this server's sign-in allowlist. Ask the server's admin to add them, "
                    "or they cannot sign in and accept.")


def invite(db: Connection, project: dict, inviter: dict, login: str) -> dict:
    """Invite the GitHub account that has this username now. Returns the owner's view of the invitation."""
    from . import users
    from .email import notify_invitation

    project_id = int(project["id"])
    wanted = clean_login(login)
    account = users.github_account(wanted)
    if account is None:
        raise ValueError("There is no GitHub user named " + wanted + ".")
    github_id, login = int(account["id"]), str(account["login"])
    person = fetch_one(db, "SELECT * FROM users WHERE github_id = :g", {"g": github_id})
    if is_admin(person) or login.lower() in admin_logins():
        raise ValueError(login + " is an admin of this server and already sees every project.")
    with transaction(db):
        if person is not None:
            lock(db, "membership", int(person["id"]))
        lock(db, "invitation", project_id, github_id)
        current = membership(db, project_id, int(person["id"])) if person is not None else None
        if current is not None and current["status"] == "approved":
            raise ValueError(login + " is already in this project.")
        if current is not None and current["status"] == "pending":
            raise ValueError(login + " already asked to join. Approve their request instead.")
        if fetch_one(db, "SELECT id FROM project_invitations WHERE project_id = :p AND github_id = :g AND status = 'open'",
                     {"p": project_id, "g": github_id}) is not None:
            raise ValueError(login + " is already invited.")
        cur = db.execute(
            """INSERT INTO project_invitations (project_id, github_id, login, avatar_url, invited_by, created_at)
               VALUES (:p, :g, :login, :avatar, :by, :now) RETURNING id""",
            {"p": project_id, "g": github_id, "login": login, "avatar": str(account.get("avatar_url") or ""),
             "by": int(inviter["id"]), "now": now_iso()},
        )
        invitation_id = int(cur.fetchone()["id"])
    if person is not None and may_sign_in(person):
        notify_invitation(db, person, inviter, project_id, invitation_id)
    return next(i for i in open_invitations(db, project_id) if i["id"] == invitation_id)


def open_invitations(db: Connection, project_id: int) -> list[dict]:
    """A project's open invitations, oldest first, for its owners."""
    rows = fetch_all(
        db,
        """SELECT i.id, i.created_at, i.avatar_url, COALESCE(u.login::text, i.login) AS login, b.login AS invited_by
           FROM project_invitations i LEFT JOIN users u ON u.github_id = i.github_id LEFT JOIN users b ON b.id = i.invited_by
           WHERE i.project_id = :p AND i.status = 'open' ORDER BY i.id""",
        {"p": project_id},
    )
    return [{"id": int(r["id"]), "login": str(r["login"]), "avatar_url": str(r["avatar_url"]),
             "invited_by": str(r.get("invited_by") or ""), "created_at": str(r["created_at"]),
             "may_sign_in": may_sign_in(str(r["login"]))} for r in rows]


def my_invitations(db: Connection, user: dict) -> list[dict]:
    """The person's open invitations: the project's name and who sent it. Nothing else about the project."""
    if is_admin(user) or int(user.get("github_id") or 0) <= 0:
        return []
    rows = fetch_all(
        db,
        """SELECT i.id, p.name AS project_name, b.login AS invited_by
           FROM project_invitations i JOIN projects p ON p.id = i.project_id LEFT JOIN users b ON b.id = i.invited_by
           WHERE i.github_id = :g AND i.status = 'open' ORDER BY i.id""",
        {"g": int(user["github_id"])},
    )
    return [{"id": int(r["id"]), "project_name": str(r["project_name"]), "invited_by": str(r.get("invited_by") or "")}
            for r in rows]


def cancel_invitation(db: Connection, project_id: int, invitation_id: int, decided_by: int) -> None:
    cur = db.execute(
        """UPDATE project_invitations SET status = 'cancelled', decided_by = :by, decided_at = :now
           WHERE id = :id AND project_id = :p AND status = 'open'""",
        {"by": decided_by, "now": now_iso(), "id": invitation_id, "p": project_id},
    )
    if cur.rowcount != 1:
        raise InvitationNotFound()


def answer_invitation(db: Connection, user: dict, invitation_id: int, accept: bool) -> dict:
    """Accept (the person becomes a member) or decline. Returns {project_id, project_name}. The one UPDATE decides:
    it matches only an open invitation of this GitHub account, so it cannot be used twice or by someone else."""
    if is_admin(user):
        raise ValueError("The admin already sees every project.")
    github_id, user_id = int(user.get("github_id") or 0), int(user["id"])
    if github_id <= 0:
        raise InvitationNotFound()
    with transaction(db):
        lock(db, "membership", user_id)
        now = now_iso()
        row = db.execute(
            """UPDATE project_invitations SET status = :status, decided_by = :u, decided_at = :now
               WHERE id = :id AND github_id = :g AND status = 'open' RETURNING project_id, invited_by""",
            {"status": "accepted" if accept else "declined", "u": user_id, "now": now, "id": invitation_id, "g": github_id},
        ).fetchone()
        name = fetch_value(db, "SELECT name FROM projects WHERE id = :p", {"p": int(row["project_id"])}) if row else None
        if row is None or name is None:
            raise InvitationNotFound()
        project_id = int(row["project_id"])
        if accept:
            # Someone already in the project keeps their role.
            db.execute(
                """INSERT INTO project_members (project_id, user_id, role, status, requested_at, decided_by, decided_at)
                   VALUES (:p, :u, 'member', 'approved', :now, :by, :now)
                   ON CONFLICT (project_id, user_id) DO UPDATE SET role = 'member', status = 'approved',
                       decided_by = :by, decided_at = :now, decision_note = ''
                   WHERE project_members.status <> 'approved'""",
                {"p": project_id, "u": user_id, "now": now, "by": int(row["invited_by"])},
            )
    return {"project_id": project_id, "project_name": str(name)}
