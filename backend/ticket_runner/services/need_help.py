"""Need-help steps, replies, and the email sent when a ticket starts waiting for a person."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from ..coerce import to_int, to_str, trim
from ..config import now_iso
from ..db import Connection, fetch_one
from .log_scrub import scrub_shared

log = logging.getLogger("ticket_runner.need_help")

STEPS_MAX = 4000
REPLY_MAX = 2000

LEASE_STEPS = """The agent stopped sending heartbeats, so the job lease expired too many times.

1. Open the ticket's Log and see where the agent stopped.
2. Fix the machine, the agent, or the ticket.
3. Move the ticket back to to-do so another agent can continue the existing branch.
"""

LEASE_REPLY = "Looked at the log. Continue the existing branch and pull request."

NO_CI_STEPS = """This repository has no CI checks on the pull request.

1. Add a workflow that runs on pull requests, or wait until checks appear.
2. Confirm the checks on the pull request:
```
gh pr checks
```
3. Move the ticket back to to-do once checks exist, or say that this repository has none.
"""

NO_CI_REPLY = "CI checks are on the pull request. Continue the existing branch."

CLOSED_STEPS = """The pull request was closed without being merged.

1. Reopen the pull request, or open a new one from the ticket branch.
2. Check its state:
```
gh pr view
```
3. Move the ticket back to to-do if an agent should continue.
"""

CLOSED_REPLY = "The pull request is open again. Continue the existing branch."

MERGE_STEPS = """Merging the pull request failed three times in a row.

1. Open the pull request and read why the merge failed.
2. Fix the conflict, the failing check, or the branch protection.
3. Merge it yourself, or move the ticket back to to-do for another try.
"""

MERGE_REPLY = "The merge problem is fixed. Try merging again."

LEGACY_STEPS = """A person needs to look at this ticket.

1. Read the note on the ticket.
2. Add the missing decision, access, or fix.
3. Move the ticket back to to-do.
"""

LEGACY_REPLY = "The missing details are in this answer. Continue from the existing work."


def as_flag(value: Any) -> bool:
    """True when a report marks that only a person can do the next step."""
    if value is True or value == 1:
        return True
    if isinstance(value, str) and trim(value).lower() in ("1", "true", "yes"):
        return True
    return False


def clean_text(value: Any, limit: int) -> str:
    """Scrub secrets and host paths, then cut to the stored length."""
    text = scrub_shared(trim(to_str(value)))
    if len(text) > limit:
        raise ValueError(f"The text must be {limit} characters or fewer.")
    return text


def clean_steps(value: Any) -> str:
    return clean_text(value, STEPS_MAX)


def clean_reply(value: Any) -> str:
    return clean_text(value, REPLY_MAX)


def server_help(kind: str) -> tuple[str, str]:
    """Steps and a suggested reply for a block the server itself sets."""
    table = {
        "lease": (LEASE_STEPS, LEASE_REPLY),
        "no_ci": (NO_CI_STEPS, NO_CI_REPLY),
        "pr_closed": (CLOSED_STEPS, CLOSED_REPLY),
        "merge": (MERGE_STEPS, MERGE_REPLY),
        "legacy": (LEGACY_STEPS, LEGACY_REPLY),
    }
    steps, reply = table.get(kind, table["legacy"])
    return trim(steps), trim(reply)


def blocking_line(steps: str, note: str) -> str:
    """The one sentence that says what is blocking: the first line of the steps, else of the note."""
    source = trim(steps) or trim(note)
    if source == "":
        return ""
    return source.replace("\r\n", "\n").replace("\r", "\n").split("\n", 1)[0]


CLEAR_HELP_WATCH = "help_watch = '', help_ready = '', help_ready_mailed = 0"


def notify_need_help(db: Connection, key: str) -> None:
    """Remember the pull request state, then email the responsible person and every owner. A failure never raises."""
    try:
        begin_help_watch(db, key)
    except Exception as e:  # noqa: BLE001 - a snapshot problem must not undo the block
        log.warning("need-help watch failed: %s", type(e).__name__)
    try:
        from .email import notify_ticket_need_help

        notify_ticket_need_help(db, key)
    except Exception as e:  # noqa: BLE001 - a mail problem must not undo the block
        log.warning("need-help email failed: %s", type(e).__name__)


def ticket_help_row(db: Connection, key: str) -> dict | None:
    return fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key})


def help_ready_out(ticket: dict) -> dict | None:
    """The suggestion shown on a need_help card, or None."""
    if to_str(ticket.get("status") or "") != "need_help":
        return None
    ready = _loads(ticket.get("help_ready"))
    summary = trim(to_str(ready.get("summary") or ""))
    if summary == "":
        return None
    return {
        "kind": to_str(ready.get("kind") or ""),
        "summary": summary,
        "at": to_str(ready.get("at") or ""),
        "sha": to_str(ready.get("sha") or ""),
        "reply": trim(to_str(ready.get("reply") or "")),
    }


def begin_help_watch(db: Connection, key: str, now: datetime | None = None) -> None:
    """Store the pull request state when a ticket starts to need a human, or the first known state after deploy."""
    ticket = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key})
    if ticket is None or to_str(ticket.get("status") or "") != "need_help":
        return
    if trim(to_str(ticket.get("help_watch") or "")) != "":
        return
    rows = _pr_rows(db, ticket)
    if not rows:
        return
    required = _required_checks(db, ticket)
    watch = {"prs": [_snapshot(row, required) for row in rows]}
    db.execute(
        "UPDATE tickets SET help_watch = :w, help_ready = '', updated_at = :now WHERE ticket_key = :k AND status = 'need_help'",
        {"w": json.dumps(watch), "now": _stamp(now), "k": key},
    )


def check_help_ready(db: Connection, ticket: dict, now: datetime | None = None) -> str:
    """Compare the stored pull request state with the current one. Suggest, never move the ticket."""
    key = to_str(ticket.get("ticket_key") or "")
    current = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key})
    if current is None or to_str(current.get("status") or "") != "need_help":
        return ""
    rows = _pr_rows(db, current)
    if rows is None:
        return ""
    if not rows:
        return ""
    if all(row.get("merged") for row in rows):
        return ""
    if trim(to_str(current.get("help_watch") or "")) == "":
        begin_help_watch(db, key, now)
        return ""
    required = _required_checks(db, current)
    watch = _loads(current.get("help_watch"))
    before = watch.get("prs") or []
    if _remember_known(before, rows, required):
        watch["prs"] = before
        db.execute(
            "UPDATE tickets SET help_watch = :w, updated_at = :now WHERE ticket_key = :k AND status = 'need_help'",
            {"w": json.dumps(watch), "now": _stamp(now), "k": key},
        )
    change = _latest_change(before, rows, required, _stamp(now), _loads(current.get("help_ready")))
    stored = trim(to_str(current.get("help_ready") or ""))
    if change is None:
        if stored != "":
            db.execute(
                "UPDATE tickets SET help_ready = '', updated_at = :now WHERE ticket_key = :k AND status = 'need_help'",
                {"now": _stamp(now), "k": key},
            )
        return ""
    encoded = json.dumps(change)
    if stored == encoded:
        return ""
    db.execute(
        "UPDATE tickets SET help_ready = :r, updated_at = :now WHERE ticket_key = :k AND status = 'need_help'",
        {"r": encoded, "now": _stamp(now), "k": key},
    )
    if to_int(current.get("help_ready_mailed") or 0) == 0:
        db.execute(
            "UPDATE tickets SET help_ready_mailed = 1 WHERE ticket_key = :k AND status = 'need_help'",
            {"k": key},
        )
        try:
            from .email import notify_ticket_help_ready

            notify_ticket_help_ready(db, key)
        except Exception as e:  # noqa: BLE001 - a mail problem must not undo the suggestion
            log.warning("help-ready email failed: %s", type(e).__name__)
    return "ready"


def _pr_rows(db: Connection, ticket: dict) -> list[dict] | None:
    """Stored pull requests of the ticket. None when one is not known yet. Empty when the ticket has none."""
    from .github_sync import pr_state_row
    from .jobs import _parse_pr_url
    from .review import ticket_pr_list

    urls = ticket_pr_list(to_str(ticket.get("pr_urls") or ""))
    if not urls:
        return []
    rows: list[dict] = []
    for url in urls:
        parsed = _parse_pr_url(url)
        found = pr_state_row(db, parsed[0], parsed[1]) if parsed else None
        if found is None:
            return None
        rows.append(found)
    return rows


def _required_checks(db: Connection, ticket: dict) -> list[str]:
    from .jobs import _required_checks as required_of
    from .projects import project_by_id

    project = project_by_id(db, to_int(ticket.get("project_id") or 0))
    return required_of(project) if project else []


def _snapshot(row: dict, required: list[str]) -> dict:
    from .jobs import ci_verdict

    mergeable = row.get("mergeable")
    return {
        "repo": to_str(row.get("repo") or ""),
        "number": to_int(row.get("number") or 0),
        "head_sha": to_str(row.get("head_sha") or ""),
        "conflict": None if mergeable is None else mergeable == 0,
        "ci": ci_verdict(row.get("checks") or {}, required)[0],
    }


def _remember_known(before: list, rows: list[dict], required: list[str]) -> bool:
    """Fill in a conflict or CI result that GitHub had not reported yet. That is not a suggestion."""
    known = {(to_str(p.get("repo") or "").lower(), to_int(p.get("number") or 0)): p
             for p in before if isinstance(p, dict)}
    changed = False
    for row in rows:
        old = known.get((to_str(row.get("repo") or "").lower(), to_int(row.get("number") or 0)))
        if old is None:
            continue
        now = _snapshot(row, required)
        if old.get("conflict") is None and now.get("conflict") is not None:
            old["conflict"] = now["conflict"]
            changed = True
        if to_str(old.get("ci") or "") in ("", "pending") and to_str(now.get("ci") or "") not in ("", "pending"):
            old["ci"] = now["ci"]
            changed = True
        if to_str(old.get("head_sha") or "") == "" and now["head_sha"] != "":
            old["head_sha"] = now["head_sha"]
            changed = True
    return changed


def _latest_change(before: list, rows: list[dict], required: list[str], at: str, previous: dict | None = None) -> dict | None:
    known = {(to_str(p.get("repo") or "").lower(), to_int(p.get("number") or 0)): p
             for p in before if isinstance(p, dict)}
    found: list[dict] = []
    for row in rows:
        old = known.get((to_str(row.get("repo") or "").lower(), to_int(row.get("number") or 0)))
        if old is None:
            continue
        now = _snapshot(row, required)
        when = to_str(row.get("gh_updated_at") or "") or at
        old_sha, new_sha = to_str(old.get("head_sha") or ""), now["head_sha"]
        if old_sha != "" and new_sha != "" and old_sha != new_sha:
            short = new_sha[:7]
            found.append({
                "kind": "commit",
                "summary": "New commit " + short,
                "at": when,
                "sha": new_sha,
                "reply": "A new commit " + short + " is on the pull request.",
            })
        if old.get("conflict") is True and now.get("conflict") is False:
            found.append({
                "kind": "conflict",
                "summary": "The conflict with the base branch is gone",
                "at": at,
                "sha": new_sha,
                "reply": "The pull request no longer conflicts with the base branch.",
            })
        if to_str(old.get("ci") or "") in ("failed", "none") and now.get("ci") == "passed":
            found.append({
                "kind": "ci",
                "summary": "CI now passes",
                "at": at,
                "sha": new_sha,
                "reply": "CI now passes on the pull request.",
            })
    if not found:
        return None
    prev = previous or {}
    for item in found:
        if (to_str(prev.get("kind") or "") == to_str(item.get("kind") or "")
                and to_str(prev.get("sha") or "") == to_str(item.get("sha") or "")
                and to_str(prev.get("at") or "") != ""):
            item["at"] = to_str(prev.get("at"))
    rank = {"commit": 2, "conflict": 1, "ci": 0}
    found.sort(key=lambda item: (to_str(item.get("at") or ""), rank.get(to_str(item.get("kind") or ""), 0)))
    return found[-1]


def _loads(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(to_str(value) if value else "")
    except ValueError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


def _stamp(now: datetime | None) -> str:
    if now is None:
        return now_iso()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(microsecond=0).isoformat()
