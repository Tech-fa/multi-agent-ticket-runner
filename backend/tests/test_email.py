"""Resend notification email: proposals, human approval, and done. Other messages: test_notifications.py."""

from __future__ import annotations

import json

import httpx
import pytest

from ticket_runner.services import email as mail
from ticket_runner.services.jobs import report_done
from ticket_runner.services.proposals import propose
from ticket_runner.services.tickets import report_ticket

from _jobs_fixtures import REPO, app, at, member, pr_obj, pr_routes, project, ticket, user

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
def owner_team(db, monkeypatch):
    pid = project(db)
    owner = user(db, "olive", 21)
    owner["email"] = "olive@example.com"
    db.execute("UPDATE users SET email = :e WHERE id = :id", {"e": owner["email"], "id": int(owner["id"])})
    alice = user(db, "alice", 22)
    member(db, pid, owner, role="owner")
    member(db, pid, alice)
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"id": "em_1"})

    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("PUBLIC_URL", "https://tickets.example.com")
    real_send = mail.send_mail

    def capture_send(**kw):
        kw["transport"] = httpx.MockTransport(handler)
        real_send(**kw)

    monkeypatch.setattr(mail, "send_mail", capture_send)
    project_row = db.execute("SELECT * FROM projects WHERE id = :id", {"id": pid}).fetchone()
    return {"db": db, "pid": pid, "owner": owner, "alice": alice, "project": project_row, "sent": sent}


def test_send_mail_noop_without_api_key(monkeypatch):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    calls = []
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: calls.append(1))
    mail.send_mail(to=["a@b.com"], subject="x", text="y")
    assert calls == []


def test_send_mail_posts_to_resend(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_key")
    monkeypatch.setenv("EMAIL_FROM", "From <from@test.invalid>")
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer re_key"
        payloads.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"id": "em_2"})

    mail.send_mail(to=["one@test.invalid", "bad"], subject="Hello", text="Body", transport=httpx.MockTransport(handler))
    assert payloads == [{"from": "From <from@test.invalid>", "to": ["one@test.invalid"], "subject": "Hello", "text": "Body"}]


def test_proposal_emails_project_owners(owner_team):
    db, alice, project = owner_team["db"], owner_team["alice"], owner_team["project"]
    propose(db, alice, project, "ticket_create", "", {"summary": "Via email"}, reason="Because")
    assert len(owner_team["sent"]) == 1
    body = owner_team["sent"][0]
    assert body["to"] == ["olive@example.com"]
    assert "proposal" in body["subject"].lower()
    assert "alice" in body["text"].lower()


def test_human_approval_report_sends_email(owner_team):
    from ticket_runner.services import jobs

    db, pid, alice = owner_team["db"], owner_team["pid"], owner_team["alice"]
    ticket(db, pid, "S-1", "in_progress", human_approval=1, claim_user_id=int(alice["id"]), claim_run_id="run-1",
           claim_machine="box", claim_agent="claude")
    db.execute("""INSERT INTO job_runs (id, kind, project_id, ticket_key, user_id, machine, agent, started_at, last_heartbeat,
                  lease_expires_at, lease_seconds) VALUES ('run-1', 'implement', :p, 'S-1', :u, 'box', 'claude', :now, :now,
                  :lease, 300)""",
               {"p": pid, "u": int(alice["id"]), "now": at(0).isoformat(), "lease": at(10).isoformat()})
    client, _ = app(pr_routes(pr_obj(ref="S-1")))
    jobs.report_done(db, alice, "run-1", [PR], "npm test", "ok", lookup=client, now=at(5))
    assert any("human approval" in m["subject"].lower() for m in owner_team["sent"])


def test_done_report_sends_email(owner_team):
    db, pid, alice = owner_team["db"], owner_team["pid"], owner_team["alice"]
    ticket(db, pid, "S-2", "in_progress", claim_user_id=int(alice["id"]), summary="Ship it")
    report_ticket(db, "S-2", "done", [PR], "", evidence="Command: npm test\nResult: exit 0\nOutput:\nok\n", merged=True)
    assert any("done" in m["subject"].lower() for m in owner_team["sent"])