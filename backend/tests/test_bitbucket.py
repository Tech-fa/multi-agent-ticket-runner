"""Ports of the tests/run.php checks that cover src/bitbucket.php outside the forge tests."""

import json

import pytest
from _core_fixtures import project_storage, row, sample_evidence  # noqa: F401

from ticket_runner.db import memory_db
from ticket_runner.services.bitbucket import bb_merge_pr
from ticket_runner.services.projects import create_project, project_auto_approve, project_by_id, set_project_auto_approve
from ticket_runner.services.review import review_once
from ticket_runner.services.tickets import claim_next_ticket, create_todo_ticket, report_ticket


def test_auto_approve_merges_a_finished_ticket_and_leaves_other_projects_in_review():
    db = memory_db()
    alpha = create_project(db, "Alpha", "", "main", "", "A")
    beta = create_project(db, "Beta", "", "main", "", "B")
    alpha_id = int(alpha["id"])
    beta_id = int(beta["id"])
    assert not project_auto_approve(alpha), "auto-approve starts on"
    set_project_auto_approve(db, alpha_id, True)
    assert project_auto_approve(project_by_id(db, alpha_id)), "auto-approve did not stick"
    with pytest.raises(ValueError):
        set_project_auto_approve(db, 99999, True)

    create_todo_ticket(db, "Alpha work", "", "A", alpha_id)
    claim_next_ticket(db)
    report_ticket(db, "A-1", "done", ["https://github.com/org/repo/pull/1"], "", sample_evidence(), True)
    assert row(db, "A-1")["status"] == "done", "an auto-approved report waited in review"
    assert row(db, "A-1")["pr_urls"] == "https://github.com/org/repo/pull/1", "the pull request was dropped"

    create_todo_ticket(db, "Beta work", "", "B", beta_id)
    db.execute("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/2', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'")
    db.execute("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/9', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'A-1'")
    merged = []
    line = review_once(db, lambda *a: {"state": "OPEN", "review_decision": "", "comments": []}, None,
                       lambda url, dirs: merged.append(url))
    assert line == "A-1 merged", "auto-approve did not merge: " + line
    assert merged == ["https://github.com/org/repo/pull/9"], "merged the wrong pull request: " + json.dumps(merged)
    assert row(db, "A-1")["status"] == "done", "the auto-approved ticket stayed in review"
    assert row(db, "B-2")["status"] == "in_review", "the other project was merged"

    db.execute("UPDATE tickets SET status = 'in_review' WHERE ticket_key = 'A-1'")

    def lookup(*a):
        raise RuntimeError("lookup ran")

    def refuse(*a):
        raise RuntimeError("branch protection")

    failed = review_once(db, lookup, [alpha_id], refuse)
    assert "A-1 merge failed" in failed, "a failed merge was hidden: " + failed
    assert row(db, "A-1")["status"] == "in_review", "a failed merge changed the ticket"

    calls = []

    def client(method, path, payload=None):
        calls.append([method, path, payload])
        return 200, {"state": "MERGED"}

    bb_merge_pr(client, "https://bitbucket.org/ws/repo/pull-requests/8")
    assert calls == [["POST", "/repositories/ws/repo/pullrequests/8/merge", {"close_source_branch": False, "merge_strategy": "merge_commit"}]], "bitbucket merge request " + repr(calls)
    with pytest.raises(RuntimeError) as e:
        bb_merge_pr(lambda *a: (400, {"error": {"message": "not open"}}), "https://bitbucket.org/ws/repo/pull-requests/8")
    assert "not open" in str(e.value), "a refused bitbucket merge was accepted"
