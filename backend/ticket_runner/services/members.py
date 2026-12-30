"""Project membership: join requests, the decision on them, owners and members.

One row per (project, user). A user asks to join (pending); the instance admin or one of the project's owners
approves or rejects. A person can be in, and ask to join, any number of projects. Leaving, cancelling a request,
or being removed sets the row to "left"; asking again reuses the row. The other way in is an invitation
(services/invitations.py), the only one for a hidden project.

Roles in a project: the instance admin sees and changes everything. An owner changes the project, its
tickets and requirements. A member reads them (and, in a later step, proposes changes).
"""

from __future__ import annotations


from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, lock, transaction
from .repo_access import project_access
from .users import is_admin

MEMBER_ROLES = ("owner", "member")
ACTIVE = ("pending", "approved")
NOTE_MAX = 500


def _clean_note(note: str) -> str:
    note = (note or "").strip()
    if len(note) > NOTE_MAX:
        raise ValueError("Keep the note under " + str(NOTE_MAX) + " characters.")
    return note


def membership(db: Connection, project_id: int, user_id: int) -> dict | None:
    return fetch_one(db, "SELECT * FROM project_members WHERE project_id = :p AND user_id = :u",
                     {"p": project_id, "u": user_id})


def project_role(db: Connection, user: dict | None, project_id: int) -> str | None:
    """'admin', 'owner', 'member', or None when the user cannot see the project."""
    if user is None:
        return None
    if is_admin(user):
        return "admin"
    row = membership(db, project_id, int(user["id"]))
    if row is None or row["status"] != "approved":
        return None
    return "owner" if row["role"] == "owner" else "member"


def visible_project_ids(db: Connection, user: dict) -> set[int] | None:
    """None means every project (the admin)."""
    if is_admin(user):
        return None
    rows = fetch_all(db, "SELECT project_id FROM project_members WHERE user_id = :u AND status = 'approved'",
                     {"u": int(user["id"])})
    return {int(r["project_id"]) for r in rows}


def hidden_from(db: Connection, user: dict) -> list[int]:
    """The hidden projects this person is not in. What they did there before is not shown to them any more."""
    if is_admin(user):
        return []
    rows = fetch_all(db, """SELECT p.id FROM projects p WHERE p.hidden = 1 AND NOT EXISTS (
                              SELECT 1 FROM project_members m
                              WHERE m.project_id = p.id AND m.user_id = :u AND m.status = 'approved')""",
                     {"u": int(user["id"])})
    return [int(r["id"]) for r in rows]


def close_invitations(db: Connection, project_id: int, user_id: int, status: str) -> None:
    """Close the person's open invitation to the project, so it cannot be used later."""
    db.execute("""UPDATE project_invitations SET status = :s, decided_at = :now
                  WHERE project_id = :p AND status = 'open' AND github_id = (SELECT github_id FROM users WHERE id = :u)""",
               {"s": status, "now": now_iso(), "p": project_id, "u": user_id})


def approved_count(db: Connection, project_id: int) -> int:
    """How many approved owners and members the project has."""
    return int(fetch_value(db, "SELECT COUNT(*) FROM project_members WHERE project_id = :p AND status = 'approved'",
                           {"p": int(project_id)}) or 0)


def approved_logins(db: Connection, project_id: int) -> set[str]:
    """GitHub logins of the project's approved owners and members, lowercased."""
    rows = fetch_all(db, """SELECT u.login FROM project_members m JOIN users u ON u.id = m.user_id
                            WHERE m.project_id = :p AND m.status = 'approved'""", {"p": int(project_id)})
    return {str(r["login"]).lower() for r in rows if r.get("login")}


def user_memberships(db: Connection, user_id: int) -> list[dict]:
    """The user's memberships that still mean something (not left), newest first, with the project name. A refused
    request to a project that is hidden now is left out: that person may not see its name any more."""
    rows = fetch_all(
        db,
        """SELECT m.*, p.name AS project_name FROM project_members m JOIN projects p ON p.id = m.project_id
           WHERE m.user_id = :u AND m.status != 'left' AND NOT (m.status = 'rejected' AND p.hidden = 1)
           ORDER BY m.requested_at DESC, m.id DESC""",
        {"u": user_id},
    )
    return [membership_out(r) for r in rows]


def membership_out(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "project_id": int(row["project_id"]),
        "project_name": str(row.get("project_name") or ""),
        "role": str(row["role"]),
        "status": str(row["status"]),
        "note": str(row.get("note") or ""),
        "decision_note": str(row.get("decision_note") or ""),
        "requested_at": str(row.get("requested_at") or ""),
        "decided_at": str(row.get("decided_at") or ""),
    }


def add_owner(db: Connection, project_id: int, user_id: int, decided_by: int | None = None) -> None:
    """Make the user an approved owner (the creator of a project)."""
    now = now_iso()
    db.execute(
        """INSERT INTO project_members (project_id, user_id, role, status, requested_at, decided_by, decided_at)
           VALUES (:p, :u, 'owner', 'approved', :now, :by, :now)
           ON CONFLICT (project_id, user_id) DO UPDATE SET role = 'owner', status = 'approved',
               decided_by = :by, decided_at = :now""",
        {"p": project_id, "u": user_id, "now": now, "by": decided_by if decided_by is not None else user_id},
    )


def request_join(db: Connection, user: dict, project_id: int, note: str = "") -> dict:
    """Ask to join a project. Refused when already in it or already asked."""
    if is_admin(user):
        raise ValueError("The admin already sees every project.")
    note = _clean_note(note)
    user_id = int(user["id"])
    with transaction(db):
        lock(db, "membership", user_id)  # one change to this person's memberships at a time
        project = fetch_one(db, "SELECT id, name, hidden FROM projects WHERE id = :id", {"id": project_id})
        current = membership(db, project_id, user_id)
        if project is None or (project["hidden"] == 1 and (current is None or current["status"] != "approved")):
            raise ValueError("That project does not exist.")
        if current is not None and current["status"] == "approved":
            raise ValueError("You are already in " + str(project["name"]) + ".")
        if current is not None and current["status"] == "pending":
            raise ValueError("You already asked to join " + str(project["name"]) + ". Its owners decide.")
        now = now_iso()
        db.execute(
            """INSERT INTO project_members (project_id, user_id, role, status, requested_at, note)
               VALUES (:p, :u, 'member', 'pending', :now, :note)
               ON CONFLICT (project_id, user_id) DO UPDATE SET role = 'member', status = 'pending',
                   requested_at = :now, note = :note, decided_by = NULL, decided_at = '', decision_note = ''""",
            {"p": project_id, "u": user_id, "now": now, "note": note},
        )
    row = membership(db, project_id, user_id)
    assert row is not None
    from .email import notify_join_request

    notify_join_request(db, user, project_id, note, row)
    return row


def leave_project(db: Connection, user_id: int, project_id: int) -> None:
    """Leave a project, or cancel a pending request to join it."""
    row = membership(db, project_id, user_id)
    if row is None or row["status"] not in ACTIVE:
        raise ValueError("You are not in that project.")
    with transaction(db):
        lock(db, "membership", user_id)
        db.execute("UPDATE project_members SET status = 'left', decided_at = :now WHERE id = :id",
                   {"now": now_iso(), "id": int(row["id"])})
        if row["status"] == "approved":
            close_invitations(db, project_id, user_id, "cancelled")


def pending_requests(db: Connection, project_id: int | None = None) -> list[dict]:
    """Waiting join requests, oldest first: every project's, or one project's (for its owners)."""
    only = "" if project_id is None else " AND m.project_id = :p"
    rows = fetch_all(
        db,
        """SELECT m.*, p.name AS project_name, p.github_repo, p.installation_id, u.login, u.name AS user_name,
                  u.avatar_url
           FROM project_members m JOIN projects p ON p.id = m.project_id JOIN users u ON u.id = m.user_id
           WHERE m.status = 'pending'""" + only + " ORDER BY m.requested_at ASC, m.id ASC",
        {} if project_id is None else {"p": project_id},
    )
    # Whether each person can push to the project's repository, so the admin knows whom to add on GitHub.
    from .repo_access import app_may_write

    return [{**membership_out(r), "user": _user_summary(r), "github_repo": str(r.get("github_repo") or ""),
             "github_access": project_access(r, str(r["login"])),
             "app_may_write": app_may_write(r)} for r in rows]


def decide_request(db: Connection, request_id: int, approve: bool, decided_by: int, note: str = "",
                   project_id: int | None = None) -> dict:
    """Approve or reject a pending request. project_id: only a request to join that project (an owner deciding)."""
    note = _clean_note(note)
    with transaction(db):
        row = fetch_one(db, "SELECT user_id FROM project_members WHERE id = :id", {"id": request_id})
        if row is not None:
            lock(db, "membership", int(row["user_id"]))
        row = fetch_one(db, "SELECT * FROM project_members WHERE id = :id", {"id": request_id})
        if row is None or row["status"] != "pending" or (project_id is not None and int(row["project_id"]) != project_id):
            raise ValueError("That request is not pending.")
        db.execute(
            """UPDATE project_members SET status = :status, decided_by = :by, decided_at = :now, decision_note = :note
               WHERE id = :id""",
            {"status": "approved" if approve else "rejected", "by": decided_by, "now": now_iso(), "note": note,
             "id": request_id},
        )
        if approve:
            close_invitations(db, int(row["project_id"]), int(row["user_id"]), "accepted")
    found = fetch_one(db, "SELECT * FROM project_members WHERE id = :id", {"id": request_id})
    assert found is not None
    return found


def list_members(db: Connection, project_id: int) -> list[dict]:
    """The approved owners and members of a project, owners first, each with their GitHub access to its
    repository (services/repo_access.py)."""
    project = fetch_one(db, "SELECT github_repo, installation_id FROM projects WHERE id = :p", {"p": project_id})
    rows = fetch_all(
        db,
        """SELECT m.*, u.login, u.name AS user_name, u.avatar_url FROM project_members m JOIN users u ON u.id = m.user_id
           WHERE m.project_id = :p AND m.status = 'approved'
           ORDER BY CASE m.role WHEN 'owner' THEN 0 ELSE 1 END, u.login""",
        {"p": project_id},
    )
    from .repo_access import app_may_write

    may_write = app_may_write(project)
    return [{"user": _user_summary(r), "role": str(r["role"]), "since": str(r.get("decided_at") or ""),
             "github_access": project_access(project, str(r["login"])),
             "app_may_write": may_write} for r in rows]


def set_member_role(db: Connection, project_id: int, user_id: int, role: str) -> None:
    if role not in MEMBER_ROLES:
        raise ValueError("Role must be owner or member.")
    row = membership(db, project_id, user_id)
    if row is None or row["status"] != "approved":
        raise ValueError("That person is not a member of this project.")
    db.execute("UPDATE project_members SET role = :role WHERE id = :id", {"role": role, "id": int(row["id"])})


def remove_member(db: Connection, project_id: int, user_id: int, decided_by: int) -> None:
    row = membership(db, project_id, user_id)
    if row is None or row["status"] not in ACTIVE:
        raise ValueError("That person is not a member of this project.")
    with transaction(db):
        lock(db, "membership", user_id)
        db.execute(
            "UPDATE project_members SET status = 'left', decided_by = :by, decided_at = :now, decision_note = 'Removed.' WHERE id = :id",
            {"by": decided_by, "now": now_iso(), "id": int(row["id"])},
        )
        close_invitations(db, project_id, user_id, "cancelled")


def delete_project_members(db: Connection, project_id: int) -> None:
    db.execute("DELETE FROM project_members WHERE project_id = :p", {"p": project_id})
    db.execute("DELETE FROM project_invitations WHERE project_id = :p", {"p": project_id})


def _user_summary(row: dict) -> dict:
    return {"id": int(row["user_id"]), "login": str(row.get("login") or ""), "name": str(row.get("user_name") or ""),
            "avatar_url": str(row.get("avatar_url") or "")}
