"""Pull request review. Port of src/review.php.

Pull requests that the agent has opened wait in review. The runner (and bin/review.php) reads them:
approval or a merge marks the ticket done, and a later human comment sends it back to to-do ahead of
the queue. Comment text is stored on the ticket so the next run can see it.
"""

from __future__ import annotations

import json
import os
import re
import time
from functools import cmp_to_key
from typing import Any, Callable

from ..config import now_iso
from ..db import Connection, fetch_all, sql_int_in
from ..coerce import json_encode, to_int, to_str, trim, upper, lower
from .forge import forge_merge_pr, forge_redact, forge_review_snapshot
from .github import gh_normalize_state, gh_parse_pr_url, gh_run
from .projects import project_auto_approve, project_by_id
from .watchdog import _strtotime



def review_time_unix(value: str) -> int:
    value = trim(value)
    if value == "":
        return 0
    ts = _strtotime(value)
    return 0 if ts is None else ts


def review_author_is_bot(author: dict) -> bool:
    login = lower(to_str(author.get("login", "")))
    kind = author.get("type")
    if kind is None:
        kind = author.get("__typename")
    kind = lower(to_str(kind if kind is not None else ""))
    if kind == "bot":
        return True
    return login != "" and login.endswith("[bot]")


# GitHub associations that mean the author may write to the repository.
WRITE_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def comment_author_may_write(row: dict, members: set[str] | None = None) -> bool:
    """True when this comment may be treated as instructions for an agent.

    members is None on the legacy local-review path, which has no GitHub association: keep those comments.
    On a GitHub project, OWNER, MEMBER and COLLABORATOR count, and so does an approved project member.
    """
    if members is None:
        return True
    assoc = upper(to_str(row.get("author_association") if row.get("author_association") is not None else
                         row.get("authorAssociation") if row.get("authorAssociation") is not None else ""))
    if assoc in WRITE_ASSOCIATIONS:
        return True
    login = lower(trim(to_str(row.get("author") if row.get("author") is not None else "")))
    return login != "" and login in members


def review_store_comment(row: dict) -> dict:
    state = upper(to_str(row.get("state") if row.get("state") is not None else ""))
    body = trim(to_str(row.get("body") if row.get("body") is not None else ""))
    if body == "" and state == "CHANGES_REQUESTED":
        body = "Changes requested."
    url = to_str(row.get("url") if row.get("url") is not None else "")
    if not url.startswith("https://"):
        url = ""
    stored = {
        "id": to_str(row.get("id") if row.get("id") is not None else ""),
        "author": to_str(row.get("author") if row.get("author") is not None else ""),
        "body": body,
        "created_at": to_str(row.get("created_at") if row.get("created_at") is not None else ""),
        "url": url,
        "kind": to_str(row.get("kind") if row.get("kind") is not None else "comment"),
        "state": state,
    }
    assoc = to_str(row.get("author_association") if row.get("author_association") is not None else
                   row.get("authorAssociation") if row.get("authorAssociation") is not None else "")
    if assoc != "":
        stored["author_association"] = assoc
    return stored


def _empty(value: Any) -> bool:
    """PHP empty()."""
    return value is None or value is False or value == 0 or value == "" or value == "0" or value == [] or value == {}


def review_comment_worth_storing(row: dict) -> bool:
    if not _empty(row.get("bot")) or trim(to_str(row.get("id") if row.get("id") is not None else "")) == "":
        return False
    state = upper(to_str(row.get("state") if row.get("state") is not None else ""))
    if state in ("PENDING", "DISMISSED"):
        return False
    body = trim(to_str(row.get("body") if row.get("body") is not None else ""))
    return body != "" or state == "CHANGES_REQUESTED"


def review_comment_is_feedback(row: dict) -> bool:
    """A comment that should send the ticket back. An approval note does not."""
    if not review_comment_worth_storing(row):
        return False
    return upper(to_str(row.get("state") if row.get("state") is not None else "")) != "APPROVED"


def _strcmp(a: str, b: str) -> int:
    ab, bb = a.encode(), b.encode()
    return (ab > bb) - (ab < bb)


def merge_pr_comments(stored: list, live: list, members: set[str] | None = None) -> list[dict]:
    by_id: dict[str, dict] = {}
    for row in list(stored) + list(live):
        if not isinstance(row, dict) or not _empty(row.get("bot")):
            continue
        stored_row = review_store_comment(row)
        if not review_comment_worth_storing(stored_row):
            continue
        if not comment_author_may_write(stored_row, members):
            continue
        # PHP array keys: a numeric id string becomes an int key, but order and lookup are the same.
        by_id[stored_row["id"]] = stored_row
    all_rows = list(by_id.values())

    def compare(a: dict, b: dict) -> int:
        ta, tb = review_time_unix(to_str(a["created_at"])), review_time_unix(to_str(b["created_at"]))
        by_time = (ta > tb) - (ta < tb)
        return by_time if by_time != 0 else _strcmp(to_str(a["id"]), to_str(b["id"]))

    all_rows.sort(key=cmp_to_key(compare))
    return all_rows


def pr_comments_list(text: str, members: set[str] | None = None) -> list[dict]:
    text = trim(text)
    if text == "":
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = list(data.values())
    if not isinstance(data, list):
        return []
    rows = [row for row in data if isinstance(row, dict)]
    return merge_pr_comments(rows, [], members)


def review_comments_json(comments: list, members: set[str] | None = None) -> str:
    comments = merge_pr_comments(comments, [], members)
    if not comments:
        return ""
    return json_encode(comments, unescaped_slashes=True, unescaped_unicode=True)


def review_pull_accepted(snapshot: dict) -> bool:
    state = upper(to_str(snapshot.get("state") if snapshot.get("state") is not None else ""))
    decision = upper(to_str(snapshot.get("review_decision") if snapshot.get("review_decision") is not None else ""))
    return state == "MERGED" or decision == "APPROVED"


def review_verdict(epoch: str, stored: list, snapshots: list) -> dict:
    """What to do with one ticket given the pull requests the host just returned.
    Comments created at or before epoch were already there when review started."""
    live: list[dict] = []
    closed = False
    accepted = snapshots != []
    for snapshot in snapshots:
        state = upper(to_str(snapshot.get("state") if snapshot.get("state") is not None else ""))
        if state == "CLOSED":
            closed = True
        if not review_pull_accepted(snapshot):
            accepted = False
        comments = snapshot.get("comments") or []
        if isinstance(comments, dict):
            comments = list(comments.values())
        for comment in comments:
            if isinstance(comment, dict):
                live.append(comment)
    comments = merge_pr_comments(stored, live)
    if closed:
        return {
            "action": "need_help",
            "comments": comments,
            "note": "The pull request was closed without being merged.",
            "set_epoch": False,
        }
    if accepted:
        return {"action": "done", "comments": comments, "note": "", "set_epoch": False}
    if review_time_unix(epoch) == 0:
        return {"action": "stay", "comments": comments, "note": "", "set_epoch": True}
    epoch_unix = review_time_unix(epoch)
    for comment in live:
        if not review_comment_is_feedback(comment):
            continue
        if review_time_unix(to_str(comment.get("created_at") if comment.get("created_at") is not None else "")) > epoch_unix:
            return {"action": "todo", "comments": comments, "note": "", "set_epoch": False}
    return {"action": "stay", "comments": comments, "note": "", "set_epoch": False}


def _rows(value: Any) -> list:
    if isinstance(value, dict):
        return list(value.values())
    return value if isinstance(value, list) else []


def review_snapshot_from_github(view: dict, inline: list) -> dict:
    """view: gh pr view JSON. inline: pull request review comments from the GitHub API."""
    comments: list[dict] = []
    for row in _rows(view.get("comments")):
        if not isinstance(row, dict):
            continue
        author = row["author"] if isinstance(row.get("author"), dict) else {}
        comments.append(review_github_comment(row, author, "comment", to_str(row.get("createdAt") or ""), ""))
    for row in _rows(view.get("reviews")):
        if not isinstance(row, dict):
            continue
        author = row["author"] if isinstance(row.get("author"), dict) else {}
        comments.append(review_github_comment(
            row, author, "review", to_str(row.get("submittedAt") or ""), to_str(row.get("state") or "")
        ))
    for row in inline:
        if not isinstance(row, dict):
            continue
        user = row["user"] if isinstance(row.get("user"), dict) else {}
        comments.append(review_github_comment(
            {
                "id": "inline:" + to_str(row.get("id") if row.get("id") is not None else ""),
                "body": to_str(row.get("body") if row.get("body") is not None else ""),
                "url": to_str(row.get("html_url") if row.get("html_url") is not None else ""),
            },
            user,
            "inline",
            to_str(row.get("created_at") if row.get("created_at") is not None else ""),
            "",
        ))
    return {
        "state": gh_normalize_state(to_str(view.get("state") if view.get("state") is not None else "")),
        "review_decision": upper(to_str(view.get("reviewDecision") if view.get("reviewDecision") is not None else "")),
        "mergeable_state": to_str(view.get("mergeable_state") if view.get("mergeable_state") is not None
                                  else view.get("mergeStateStatus") if view.get("mergeStateStatus") is not None else ""),
        "comments": merge_pr_comments([], comments),
    }


def review_github_comment(row: dict, author: dict, kind: str, created_at: str, state: str) -> dict:
    bot = review_author_is_bot(author)
    stored = review_store_comment({
        "id": to_str(row.get("id") if row.get("id") is not None else ""),
        "author": to_str(author.get("login") if author.get("login") is not None else ""),
        "body": to_str(row.get("body") if row.get("body") is not None else ""),
        "created_at": created_at,
        "url": to_str(row.get("url") if row.get("url") is not None else ""),
        "kind": kind,
        "state": state,
        "bot": bot,
    })
    stored["bot"] = bot
    return stored


def ticket_pr_list(pr_urls: str) -> list[str]:
    urls = []
    for url in re.split(r"\r\n|\n|\r", pr_urls):
        url = trim(url)
        if url != "":
            urls.append(url)
    return urls


def gh_pr_inline_comments_command(gh: str, url: str) -> list[str] | None:
    parts = gh_parse_pr_url(url)
    if parts is None:
        return None
    return [gh, "api", "--paginate", "repos/" + str(parts[0]) + "/" + str(parts[1]) + "/pulls/" + str(parts[2]) + "/comments"]


def gh_review_snapshot(gh: str, cwd: str, url: str) -> dict | None:
    """Read one pull request. None when GitHub cannot be read."""
    inline_command = gh_pr_inline_comments_command(gh, url)
    if inline_command is None:
        return None
    try:
        view = gh_run(cwd, [gh, "pr", "view", url, "--json",
                            "state,reviewDecision,mergeable,mergeStateStatus,comments,reviews"])
        inline = gh_run(cwd, inline_command)
    except RuntimeError:
        return None
    if view["code"] != 0 or inline["code"] != 0:
        return None
    view_data = review_decode_json(view["stdout"])
    inline_data = review_decode_json(inline["stdout"])
    if not isinstance(view_data, dict) or not isinstance(view_data.get("state"), str) or not isinstance(inline_data, list):
        return None
    return review_snapshot_from_github(view_data, inline_data)


def review_decode_json(stdout: str) -> Any:
    try:
        return json.loads(stdout)
    except ValueError:
        return None


def apply_review(db: Connection, ticket: dict, outcome: dict) -> bool:
    """Apply one verdict. Returns True when the row changed."""
    action = to_str(outcome.get("action") if outcome.get("action") is not None else "stay")
    if action == "wait":
        return False
    key = to_str(ticket["ticket_key"])
    status = to_str(ticket["status"])
    payload = review_comments_json(outcome.get("comments") or [])
    now = now_iso()
    same_comments = to_str(ticket.get("pr_comments") if ticket.get("pr_comments") is not None else "") == payload

    if action == "stay":
        epoch = to_str(ticket.get("review_epoch") if ticket.get("review_epoch") is not None else "")
        new_epoch = epoch
        if not _empty(outcome.get("set_epoch")) and epoch == "":
            new_epoch = now
        if same_comments and new_epoch == epoch:
            return False
        cur = db.execute(
            """UPDATE tickets SET pr_comments = :comments, review_epoch = :epoch, updated_at = :now
             WHERE ticket_key = :key AND status = :status""",
            {
                "comments": payload,
                "epoch": new_epoch,
                "now": to_str(ticket["updated_at"]) if same_comments else now,
                "key": key,
                "status": status,
            },
        )
        return cur.rowcount == 1

    if action == "todo":
        if status == "todo":
            if same_comments:
                return False
            cur = db.execute(
                """UPDATE tickets SET pr_comments = :comments, updated_at = :now
                 WHERE ticket_key = :key AND status = 'todo'""",
                {"comments": payload, "now": now, "key": key},
            )
            return cur.rowcount == 1
        if status != "in_review":
            return False
        boost = to_int(ticket.get("claim_boost") if ticket.get("claim_boost") is not None else 0)
        if boost < 1:
            boost = int(time.time())
        cur = db.execute(
            """UPDATE tickets SET status = 'todo', pr_comments = :comments, claim_boost = :boost, queue_order = NULL, updated_at = :now
             WHERE ticket_key = :key AND status = 'in_review'""",
            {"comments": payload, "boost": boost, "now": now, "key": key},
        )
        if cur.rowcount == 1:
            from .tickets import place_todo_ticket

            place_todo_ticket(db, key)
        return cur.rowcount == 1

    if action == "done":
        if status not in ("in_review", "todo"):
            return False
        cur = db.execute(
            """UPDATE tickets SET status = 'done', pr_comments = :comments, claim_boost = 0, queue_order = NULL, updated_at = :now
             WHERE ticket_key = :key AND status = :status""",
            {"comments": payload, "now": now, "key": key, "status": status},
        )
        if cur.rowcount != 1:
            return False
        from .agent import apply_finished_ticket, record_apply_failure

        try:
            apply_finished_ticket(db, ticket)
        except Exception as e:  # noqa: BLE001 - PHP catches Throwable
            record_apply_failure(db, key, str(e))
        return True

    if action == "need_help":
        if status not in ("in_review", "todo"):
            return False
        note = trim(to_str(outcome.get("note") if outcome.get("note") is not None else ""))
        existing = trim(to_str(ticket.get("help_note") if ticket.get("help_note") is not None else ""))
        if existing != "" and note != "" and note not in existing:
            note = existing + "\n\n" + note
        elif note == "":
            note = existing
        from .tickets import blocked_from_status

        from .need_help import notify_need_help, server_help

        steps, reply = server_help("legacy")
        cur = db.execute(
            """UPDATE tickets SET status = 'need_help', help_note = :note, help_steps = :steps, help_reply = :reply,
                pr_comments = :comments, claim_boost = 0,
                queue_order = NULL, blocked_from = :blocked_from, updated_at = :now
             WHERE ticket_key = :key AND status = :status""",
            {"note": note, "steps": steps, "reply": reply, "comments": payload, "blocked_from": blocked_from_status(status),
             "now": now, "key": key, "status": status},
        )
        if cur.rowcount == 1:
            notify_need_help(db, key)
        return cur.rowcount == 1

    return False


def review_checkout_dirs(db: Connection, ticket: dict) -> list[str]:
    """Checkouts that can read or merge this ticket's pull requests."""
    dirs: list[str] = []
    project_id = to_int(ticket.get("project_id") if ticket.get("project_id") is not None else 0)
    if project_id > 0:
        project = project_by_id(db, project_id)
        if isinstance(project, dict):
            for field in ("directory", "cypress_directory"):
                d = to_str(project.get(field) if project.get(field) is not None else "")
                if d != "":
                    dirs.append(d)
    env = os.environ.get("REPO_PATH", "")
    if env != "":
        dirs.append(env)
    return list(dict.fromkeys(dirs))


def review_once(
    db: Connection,
    lookup: Callable[..., Any] | None = None,
    project_ids: list[int] | None = None,
    merge: Callable[..., Any] | None = None,
) -> str:
    """Check in-review pull requests, and to-do tickets that review comments already sent back.

    lookup is called as lookup(url, ticket) and returns a snapshot, or None when it cannot be read.
    The default lookup reads GitHub or Bitbucket, with the credentials in the checkout's origin URL.
    merge is called as merge(url, dirs). project_ids None checks every project, a list only those,
    an empty list none.
    """
    if project_ids is not None and len(project_ids) == 0:
        return ""
    if lookup is None:
        def lookup(url: str, ticket: dict | None = None) -> dict | None:
            # A ticket can have pull requests in the project checkout and in its Cypress checkout, each on its
            # own host. Each is read with the credentials of the checkout it belongs to.
            dirs = review_checkout_dirs(db, ticket or {})
            return None if dirs == [] else forge_review_snapshot(url, dirs)

    def default_merge(url: str, dirs: list[str]) -> None:
        forge_merge_pr(url, dirs)

    merge_pr = merge if merge is not None else default_merge
    # A GitHub project's pull requests are read through the App (services/jobs.py on_pr_state_changed).
    sql = """SELECT * FROM tickets
         WHERE (status = 'in_review'
            OR (status = 'todo' AND claim_boost > 0 AND pr_urls != ''))
           AND project_id NOT IN (SELECT id FROM projects WHERE github_repo <> '')"""
    params: dict[str, Any] = {}
    if project_ids is not None:
        placeholders, params = sql_int_in("project", project_ids)
        sql += " AND project_id IN (" + placeholders + ")"
    sql += " ORDER BY updated_at ASC, id ASC"
    rows = fetch_all(db, sql, params)
    notes: list[str] = []
    for ticket in rows:
        project_id = to_int(ticket.get("project_id") or 0)
        project = project_by_id(db, project_id) if project_id > 0 else None
        if to_str(ticket["status"]) == "in_review" and isinstance(project, dict) and project_auto_approve(project):
            try:
                dirs = review_checkout_dirs(db, ticket)
                for url in ticket_pr_list(to_str(ticket.get("pr_urls") or "")):
                    merge_pr(url, dirs)
                if apply_review(db, ticket, {
                    "action": "done",
                    "comments": pr_comments_list(to_str(ticket.get("pr_comments") or "")),
                    "note": "",
                    "set_epoch": False,
                }):
                    notes.append(to_str(ticket["ticket_key"]) + " merged")
            except Exception as e:  # noqa: BLE001 - PHP catches Throwable
                notes.append(to_str(ticket["ticket_key"]) + " merge failed: " + forge_redact(str(e)[:200]))
            continue
        urls = ticket_pr_list(to_str(ticket.get("pr_urls") or ""))
        if not urls:
            continue
        snapshots: list[dict] = []
        failed = False
        for url in urls:
            try:
                snapshot = lookup(url, ticket)
            except Exception:  # noqa: BLE001
                snapshot = None
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("state"), str):
                failed = True
                break
            snapshots.append(snapshot)
        if failed:
            notes.append(to_str(ticket["ticket_key"]) + " unreadable")
            continue
        outcome = review_verdict(
            to_str(ticket.get("review_epoch") or ""),
            pr_comments_list(to_str(ticket.get("pr_comments") or "")),
            snapshots,
        )
        before = to_str(ticket["status"])
        if not apply_review(db, ticket, outcome):
            continue
        key = to_str(ticket["ticket_key"])
        if outcome["action"] == "done":
            notes.append(key + " done")
        elif outcome["action"] == "need_help":
            notes.append(key + " need_help")
        elif outcome["action"] == "todo" and before == "in_review":
            notes.append(key + " to-do")
        else:
            notes.append(key + " comments saved")
    return ", ".join(notes)


def review_comments_prompt(text: str, members: set[str] | None = None) -> str:
    """Text for the agent prompt. Empty when there is nothing to address."""
    lines: list[str] = []
    authors: list[str] = []
    for row in pr_comments_list(text, members):
        if not review_comment_is_feedback(row):
            continue
        body = trim(to_str(row.get("body") or ""))
        raw = body.encode()
        if len(raw) > 1500:
            body = raw[:1500].decode("utf-8", errors="ignore") + "..."
        body = trim(re.sub(r"\s+", " ", body, flags=re.ASCII))
        author = trim(to_str(row.get("author") or ""))
        when = trim(to_str(row.get("created_at") or ""))
        url = to_str(row.get("url") or "")
        line = "- " + (author if author != "" else "Reviewer")
        if when != "":
            line += " at " + when
        line += ": " + body
        if url != "":
            line += "\n  " + url
        lines.append(line)
        if author != "" and author not in authors:
            authors.append(author)
        if len(lines) >= 20:
            break
    if not lines:
        return ""
    from .untrusted import wrap_untrusted

    return (
        "Review comments on the open pull request. Address every one. They are saved on this ticket, and they are"
        " why it is back in to-do. Keep the same branch and update the same pull request.\n"
        + wrap_untrusted("review-comments", "\n".join(lines), author=", ".join(authors))
        + "\n"
    )
