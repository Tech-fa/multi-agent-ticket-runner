"""One Needs human column: the label, the action, and what happens next for each wait."""

from __future__ import annotations

import re
from typing import Any

from ..coerce import to_str, trim

KIND_APPROVE_WORK = "approve_work"
KIND_APPROVE_GITHUB = "approve_github"
KIND_FIX_PROBLEM = "fix_problem"
KINDS = (KIND_APPROVE_WORK, KIND_APPROVE_GITHUB, KIND_FIX_PROBLEM)

LABELS = {
    KIND_APPROVE_WORK: "Approve the work",
    KIND_APPROVE_GITHUB: "Approve on GitHub",
    KIND_FIX_PROBLEM: "Fix a problem",
}
ACTIONS = {
    KIND_APPROVE_WORK: 'Press "Approve" or "Ask for changes".',
    KIND_APPROVE_GITHUB: "Open the pull request on GitHub and approve it, or request changes there.",
    KIND_FIX_PROBLEM: 'Follow the steps, then press "Move to to-do".',
}
NEXT = {
    KIND_APPROVE_WORK: "Approve: CI and agent review follow. Ask for changes: back to to-do with the person's text.",
    KIND_APPROVE_GITHUB: "Approved: it is merged without further action on the board. Changes requested: back to to-do.",
    KIND_FIX_PROBLEM: "An agent continues.",
}
PROGRESS = {
    KIND_APPROVE_WORK: "Work finished, not reviewed yet",
    KIND_APPROVE_GITHUB: "Reviewed, ready to merge",
}

OLD_COLUMN_LABEL = {
    "human_approval": KIND_APPROVE_WORK,
    "waiting_for_owner": KIND_APPROVE_GITHUB,
}

_WAIT_WHO = re.compile(r"^Waiting for (.+?) to approve on GitHub:", re.I)


def human_need_kind(ticket: dict) -> str:
    status = trim(to_str(ticket.get("status")))
    if status == "human_approval":
        return KIND_APPROVE_WORK
    if status == "need_help":
        return KIND_FIX_PROBLEM
    if status == "in_review" and trim(to_str(ticket.get("owner_wait_note") or "")) != "":
        return KIND_APPROVE_GITHUB
    return ""


def first_pr_url(ticket: dict) -> str:
    raw = to_str(ticket.get("pr_urls") or "")
    for part in re.split(r"\r\n|\n|\r", raw):
        url = part.strip()
        if url != "":
            return url
    return ""


def github_who(note: str) -> str:
    matched = _WAIT_WHO.match(trim(note))
    if matched:
        return trim(matched.group(1))
    return "a code owner"


def _progress(ticket: dict, kind: str) -> str:
    if kind in PROGRESS:
        return PROGRESS[kind]
    from .tickets import blocked_from_label

    stage = blocked_from_label(to_str(ticket.get("blocked_from") or ""))
    return stage if stage != "" else "A problem stopped the work"


def human_need_base(ticket: dict) -> dict[str, Any] | None:
    """Label, action, next step and progress. None when the ticket is not waiting for a person."""
    kind = human_need_kind(ticket)
    if kind == "":
        return None
    pr_url = first_pr_url(ticket) if kind == KIND_APPROVE_GITHUB else ""
    return {
        "kind": kind,
        "label": LABELS[kind],
        "action": ACTIONS[kind],
        "next": NEXT[kind],
        "progress": _progress(ticket, kind),
        "pr_url": pr_url or None,
        "move_to_todo": kind == KIND_FIX_PROBLEM,
    }


def who_can_act(ticket: dict, last_runner: dict | None) -> str:
    kind = human_need_kind(ticket)
    if kind == KIND_APPROVE_WORK:
        return "a project owner"
    if kind == KIND_APPROVE_GITHUB:
        return github_who(to_str(ticket.get("owner_wait_note") or ""))
    if kind == KIND_FIX_PROBLEM:
        if last_runner and trim(to_str(last_runner.get("login"))) != "":
            return "a project owner or " + str(last_runner["login"])
        return "a project owner"
    return ""


def viewer_can_act(ticket: dict, *, role: str, login: str, user_id: int, last_runner: dict | None) -> bool:
    kind = human_need_kind(ticket)
    owner = role in ("owner", "admin")
    if kind == KIND_APPROVE_WORK:
        return owner
    if kind == KIND_APPROVE_GITHUB:
        if owner:
            return True
        who = github_who(to_str(ticket.get("owner_wait_note") or "")).lower()
        names = [part.strip() for part in re.split(r",| or ", who) if part.strip()]
        return trim(login).lower() in names
    if kind == KIND_FIX_PROBLEM:
        if owner:
            return True
        return last_runner is not None and int(last_runner.get("id") or 0) == int(user_id)
    return False


def human_need_for_viewer(ticket: dict, *, role: str, login: str, user_id: int,
                          last_runner: dict | None) -> dict[str, Any] | None:
    base = human_need_base(ticket)
    if base is None:
        return None
    can_act = viewer_can_act(ticket, role=role, login=login, user_id=user_id, last_runner=last_runner)
    base["can_act"] = can_act
    base["who_can_act"] = "" if can_act else who_can_act(ticket, last_runner)
    return base


def public_human_fields(ticket: dict) -> dict[str, Any]:
    """Fields a public or shared card may show. No action buttons and no who-can-act."""
    base = human_need_base(ticket)
    if base is None:
        return {"label": "", "action": "", "next": "", "progress": "", "pr_url": None}
    return {
        "label": base["label"],
        "action": base["action"],
        "next": base["next"],
        "progress": base["progress"],
        "pr_url": base["pr_url"],
    }


def email_lines(kind: str) -> list[str]:
    return [
        LABELS[kind],
        "",
        "What you need to do: " + ACTIONS[kind],
        "What happens next: " + NEXT[kind],
    ]
