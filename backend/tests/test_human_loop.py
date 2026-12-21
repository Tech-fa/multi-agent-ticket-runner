"""Human-in-the-loop: optional human approval column, epic flag, dependencies, and testing-branch projects."""

from __future__ import annotations

import pytest

from _jobs_fixtures import REPO, app, at, changed, pr_obj, pr_routes, row, ticket
from ticket_runner.services import jobs
from ticket_runner.services.projects import project_by_id, set_project_human_interview
from ticket_runner.services.tickets import approve_human_ticket, next_ready_ticket
from ticket_runner.services.workitems import dependency_blockers, epic_human_approval, ticket_status_map


PR = f"https://github.com/{REPO}/pull/5"


@pytest.fixture
def dbpath(pg_database, monkeypatch):
    monkeypatch.delenv("JOB_LEASE_SECONDS", raising=False)
    return pg_database


@pytest.fixture
def db(dbpath):
    from ticket_runner.db import open_database

    conn = open_database(dbpath)
    yield conn
    conn.close()


@pytest.fixture
def team(db):
    from _jobs_fixtures import member, project, user

    pid = project(db)
    alice = user(db, "alice", 1)
    member(db, pid, alice)
    return {"db": db, "pid": pid, "alice": alice}


def test_human_approval_flag_sends_report_done_to_human_column(team):
    db, pid, alice = team["db"], team["pid"], team["alice"]
    ticket(db, pid, "S-1", "in_progress", human_approval=1, claim_user_id=int(alice["id"]), claim_run_id="run-1",
           claim_machine="box", claim_agent="claude")
    db.execute("""INSERT INTO job_runs (id, kind, project_id, ticket_key, user_id, machine, agent, started_at, last_heartbeat,
                  lease_expires_at, lease_seconds) VALUES ('run-1', 'implement', :p, 'S-1', :u, 'box', 'claude', :now, :now,
                  :lease, 300)""",
               {"p": pid, "u": int(alice["id"]), "now": at(0).isoformat(), "lease": at(10).isoformat()})
    client, _ = app(pr_routes(pr_obj(ref="S-1")))
    jobs.report_done(db, alice, "run-1", [PR], "npm test", "ok", lookup=client, now=at(5))
    assert row(db, "S-1")["status"] == "human_approval"


def test_epic_human_approval_inherits_to_ticket(team):
    db, pid = team["db"], team["pid"]
    db.execute("INSERT INTO epics (project_id, epic_id, name, description, sort_order, human_approval) "
               "VALUES (:p, 'E1', 'Epic', '', 0, 1)", {"p": pid})
    t = ticket(db, pid, "S-2", epic="E1")
    from ticket_runner.services.tickets import ticket_wants_human_approval

    assert epic_human_approval(db, pid, "E1")
    assert ticket_wants_human_approval(db, t)


def test_dependency_blocks_while_upstream_in_human_approval(team):
    assert dependency_blockers({"depends_on": "T-UP"}, {"T-UP": "human_approval"}) == {"T-UP": "human_approval"}
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "T-UP", "human_approval")
    ticket(db, pid, "T-DOWN", "todo", depends_on="T-UP")
    todos = [row(db, "T-DOWN")]
    assert next_ready_ticket(todos, ticket_status_map(db)) is None


def test_human_approve_moves_ticket_to_in_review(team):
    db, pid = team["db"], team["pid"]
    ticket(db, pid, "S-3", "human_approval", pr_urls=PR)
    approve_human_ticket(db, "S-3")
    assert row(db, "S-3")["status"] == "in_review"
    assert row(db, "S-3")["ci_state"] == "pending"


def test_human_interview_requires_testing_branch(team):
    db, pid = team["db"], team["pid"]
    with pytest.raises(ValueError, match="testing branch"):
        set_project_human_interview(db, pid, True, "")


def test_pull_request_must_target_testing_branch_when_human_interview_on(team):
    db, pid = team["db"], team["pid"]
    set_project_human_interview(db, pid, True, "testing")
    t = ticket(db, pid, "S-4", "in_progress")
    proj = project_by_id(db, pid)
    client, _ = app(pr_routes(pr_obj(ref="S-4", number=6), files=changed("src/a.py", ".agents/skills/project/SKILL.md")))
    problems, _ = jobs.pull_request_check(client, proj, t, [f"https://github.com/{REPO}/pull/6"], "npm test",
                                          jobs.project_config(proj))
    assert any("testing" in p for p in problems)