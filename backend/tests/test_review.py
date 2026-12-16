"""Ports of the tests/run.php tests that cover src/review.php.

run_ticket_once is in runner.py; these tests call review_once directly with injected lookups, as the PHP
tests do.
"""

from __future__ import annotations

from datetime import datetime, timezone

from _core_fixtures import project_storage, row, sample_evidence  # noqa: F401

from ticket_runner.db import memory_db
from ticket_runner.services.agent import agent_command
from ticket_runner.services.review import (
    gh_pr_inline_comments_command,
    review_once,
    review_snapshot_from_github,
    review_time_unix,
)
from ticket_runner.services.tickets import claim_next_ticket, create_todo_ticket, report_ticket


def gmdate_c(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def test_in_review_does_not_block_the_next_ticket_and_a_review_comment_goes_to_the_front():
    db = memory_db()
    create_todo_ticket(db, "Waiting", "")
    create_todo_ticket(db, "Opened a pull request", "")
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'T-2'")
    report_ticket(db, "T-2", "done", ["https://github.com/org/repo/pull/2"], "", sample_evidence())
    assert claim_next_ticket(db)["ticket_key"] == "T-1", "in review blocked the queue"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'T-1'")
    epoch = row(db, "T-2")["review_epoch"]
    early = gmdate_c(review_time_unix(epoch) - 60)
    later = gmdate_c(review_time_unix(epoch) + 60)

    def comment(id, body, at, state=""):
        return {"id": id, "author": "ada", "body": body, "created_at": at,
                "url": "https://github.com/org/repo/pull/2#issuecomment-" + id, "kind": "comment", "state": state}

    def opened(comments, decision="REVIEW_REQUIRED"):
        return {"state": "OPEN", "review_decision": decision, "comments": comments}

    saved_early = review_once(db, lambda url, ticket=None: opened([comment("old", "Already on the pull request", early)]))
    assert saved_early == "T-2 comments saved", "existing comment was treated as new: " + saved_early
    assert row(db, "T-2")["status"] == "in_review", "an old comment left review"
    assert "Already on the pull request" in row(db, "T-2")["pr_comments"], "old comment was not stored"

    sent_back = review_once(db, lambda url, ticket=None: opened([
        comment("old", "Already on the pull request", early),
        comment("new", "Please rename the helper.", later),
    ]))
    assert sent_back == "T-2 to-do", "new comment did not send the ticket back: " + sent_back
    saved = row(db, "T-2")
    assert saved["status"] == "todo" and int(saved["claim_boost"]) > 0, "review feedback was not put first"
    assert saved["pr_urls"] == "https://github.com/org/repo/pull/2" and "Please rename the helper." in saved["pr_comments"], \
        "comment or pull request was dropped"
    claimed = claim_next_ticket(db)
    assert isinstance(claimed, dict) and claimed["ticket_key"] == "T-2", "older to-do ticket ran before the review feedback"
    prompt = "\n".join(agent_command({
        "agent_bin": "agent",
        "php_binary": "/usr/local/bin/php",
        "app_root": "/home/user/ticket-runner",
        "repo_path": "/home/user/repo",
        "base_branch": "main",
        "skill_path": "/home/user/ticket-runner/docs/skill.md",
        "log_path": "/tmp/agent.log",
    }, claimed))
    assert "Please rename the helper." in prompt and "https://github.com/org/repo/pull/2" in prompt, "prompt is missing the saved review"


def test_approval_marks_the_ticket_done_a_bot_comment_does_not_and_a_closed_pull_request_needs_help():
    db = memory_db()
    create_todo_ticket(db, "Feature", "")
    claim_next_ticket(db)
    report_ticket(db, "T-1", "done", ["https://github.com/org/repo/pull/8"], "", sample_evidence())
    epoch = row(db, "T-1")["review_epoch"]
    later = gmdate_c(review_time_unix(epoch) + 120)
    bot = review_once(db, lambda url, ticket=None: {
        "state": "OPEN",
        "review_decision": "",
        "comments": [{
            "id": "bot", "author": "dependabot[bot]", "body": "Bump the lockfile", "created_at": later,
            "url": "https://github.com/org/repo/pull/8#issuecomment-bot", "kind": "comment", "state": "", "bot": True,
        }],
    })
    assert bot == "", "a bot comment changed the ticket: " + bot
    assert row(db, "T-1")["status"] == "in_review" and row(db, "T-1")["pr_comments"] == "", "bot comment was stored"

    approved = review_once(db, lambda url, ticket=None: {
        "state": "OPEN",
        "review_decision": "APPROVED",
        "comments": [{
            "id": "ok", "author": "ada", "body": "Ship it", "created_at": later,
            "url": "https://github.com/org/repo/pull/8#pullrequestreview-1", "kind": "review", "state": "APPROVED",
        }],
    })
    assert approved == "T-1 done", "approval did not finish the ticket: " + approved
    done = row(db, "T-1")
    assert done["status"] == "done" and int(done["claim_boost"]) == 0, "approved ticket was not done"
    assert "Ship it" in done["pr_comments"] and done["pr_urls"] == "https://github.com/org/repo/pull/8", "approval comment was not kept"

    db.execute("UPDATE tickets SET status = 'in_review', claim_boost = 0 WHERE ticket_key = 'T-1'")
    closed = review_once(db, lambda url, ticket=None: {"state": "CLOSED", "review_decision": "", "comments": []})
    assert closed == "T-1 need_help", "closed pull request stayed in review: " + closed
    blocked = row(db, "T-1")
    assert blocked["status"] == "need_help" and "closed without being merged" in blocked["help_note"], "closed note missing"
    assert blocked["pr_urls"] == "https://github.com/org/repo/pull/8", "closed pull request link was cleared"


def test_a_comment_after_approval_does_not_win_and_an_unreadable_pull_request_is_left_alone():
    db = memory_db()
    create_todo_ticket(db, "Feature", "")
    db.execute("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/4', review_epoch = '2026-11-27T12:00:00+00:00' WHERE ticket_key = 'T-1'")
    line = review_once(db, lambda url, ticket=None: {
        "state": "MERGED",
        "review_decision": "",
        "comments": [{
            "id": "late", "author": "ada", "body": "Too late", "created_at": "2026-11-27T13:00:00Z",
            "url": "https://github.com/org/repo/pull/4#issuecomment-9", "kind": "comment", "state": "",
        }],
    })
    assert line == "T-1 done" and row(db, "T-1")["status"] == "done", "a merged pull request with a comment stayed open: " + line

    db.execute("UPDATE tickets SET status = 'in_review', review_epoch = '2026-11-27T12:00:00+00:00' WHERE ticket_key = 'T-1'")
    unread = review_once(db, lambda url, ticket=None: None)
    assert unread == "T-1 unreadable", "an unreadable pull request was not reported: " + unread
    assert row(db, "T-1")["status"] == "in_review", "an unreadable pull request changed the ticket"


def test_github_review_payload_keeps_human_comments_and_drops_bots():
    snapshot = review_snapshot_from_github({
        "state": "open",
        "reviewDecision": "CHANGES_REQUESTED",
        "comments": [
            {"id": "IC1", "author": {"login": "ada"}, "body": "rename it", "createdAt": "2026-11-27T18:00:00Z",
             "url": "https://github.com/org/repo/pull/1#issuecomment-1"},
            {"id": "IC2", "author": {"login": "dependabot[bot]", "type": "Bot"}, "body": "bump", "createdAt": "2026-11-27T18:01:00Z",
             "url": "https://github.com/org/repo/pull/1#issuecomment-2"},
        ],
        "reviews": [{"id": "R1", "author": {"login": "ada"}, "body": "", "submittedAt": "2026-11-27T18:02:00Z", "state": "CHANGES_REQUESTED"}],
    }, [{
        "id": 9,
        "user": {"login": "ada", "type": "User"},
        "body": "this line",
        "created_at": "2026-11-27T18:03:00Z",
        "html_url": "https://github.com/org/repo/pull/1#discussion_r9",
    }])
    ids = [c["id"] for c in snapshot["comments"]]
    assert snapshot["state"] == "OPEN" and snapshot["review_decision"] == "CHANGES_REQUESTED", "snapshot state"
    assert ids == ["IC1", "R1", "inline:9"], "comments were " + ",".join(ids)
    assert snapshot["comments"][1]["body"] == "Changes requested.", "empty change request was dropped"
    assert gh_pr_inline_comments_command("gh", "https://github.com/org/repo/pull/4") == ["gh", "api", "--paginate", "repos/org/repo/pulls/4/comments"], \
        "inline comment command"
