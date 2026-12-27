"""Need-help steps, replies, and the email sent when a ticket starts waiting for a person."""

from __future__ import annotations

import logging
from typing import Any

from ..coerce import to_str, trim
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


def notify_need_help(db: Connection, key: str) -> None:
    """Email the responsible person and every owner. A failure never raises."""
    try:
        from .email import notify_ticket_need_help

        notify_ticket_need_help(db, key)
    except Exception as e:  # noqa: BLE001 - a mail problem must not undo the block
        log.warning("need-help email failed: %s", type(e).__name__)


def ticket_help_row(db: Connection, key: str) -> dict | None:
    return fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key})
