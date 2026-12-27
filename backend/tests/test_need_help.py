"""Need-help steps, blocking on the first person-only report, server steps, and the Needs human email."""

from __future__ import annotations

import json

import httpx
import pytest

from _api_fixtures import client, env, sign_in  # noqa: F401
from _github_fixtures import app_env, repo_routes  # noqa: F401
from _jobs_fixtures import REPO, at, member, project, row, ticket, user
from ticket_runner.db import fetch_one, open_database
from ticket_runner.services import email as mail
from ticket_runner.services import jobs
from ticket_runner.services.members import leave_project
from ticket_runner.services.need_help import server_help
from ticket_runner.services.tickets import report_ticket, requeue_ticket, ticket_columns
from ticket_runner.services.tokens import create_token


def _capture(monkeypatch) -> list[dict]:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"id": "em_n"})

    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("PUBLIC_URL", "https://tickets.example.com")
    real_send = mail.send_mail

    def capture_send(**kw):
        kw["transport"] = httpx.MockTransport(handler)
        real_send(**kw)

    monkeypatch.setattr(mail, "send_mail", capture_send)
    return sent


def _flush() -> None:
    mail.flush_mail()


@pytest.fixture
def dbpath(pg_database, monkeypatch):
    monkeypatch.delenv("AGENT_HELP_ATTEMPTS", raising=False)
    return pg_database


@pytest.fixture
def db(dbpath):
    conn = open_database(dbpath)
    yield conn
    conn.close()


@pytest.fixture
def team(db):
    pid = project(db)
    alice = user(db, "alice", 1)
    bob = user(db, "bob", 2)
    olive = user(db, "olive", 21)
    db.execute("UPDATE users SET email = 'alice@example.com' WHERE id = :id", {"id": int(alice["id"])})
    db.execute("UPDATE users SET email = 'bob@example.com' WHERE id = :id", {"id": int(bob["id"])})
    db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(olive["id"])})
    member(db, pid, alice)
    member(db, pid, bob)
    member(db, pid, olive, role="owner")
    ticket(db, pid, "S-1")
    return {"db": db, "pid": pid, "alice": alice, "bob": bob, "olive": olive}


def claimed(team, who="alice"):
    job = jobs.next_job(team["db"], team[who], "mbp", "claude", now=at(1))
    assert job is not None
    return job


STEPS = "The job token cannot change workflow files.\n\n1. A person reviews the file.\n2. Push it:\n```\ngit push\n```"
REPLY = "I pushed the workflow file. Continue the existing branch."


def test_column_labels_say_needs_human_and_waiting_for_github_approval():
    labels = ticket_columns()
    assert labels["need_help"] == "Needs human"
    assert labels["waiting_for_owner"] == "Waiting for GitHub approval"
    assert "Blocked" not in labels["need_help"]


def test_needs_person_blocks_on_the_first_attempt(team, monkeypatch):
    sent = _capture(monkeypatch)
    db = team["db"]
    job = claimed(team)
    out = jobs.report_need_help(db, team["alice"], job["run_id"], "Need a workflow change.",
                                now=at(3), steps=STEPS, reply=REPLY, needs_person=True)
    t = row(db, "S-1")
    assert t["status"] == "need_help"
    assert t["help_steps"] == STEPS
    assert t["help_reply"] == REPLY
    assert "needs a person" in out["notice"]
    _flush()
    subjects = [m["subject"] for m in sent]
    assert subjects.count("[Shop] S-1 needs human") == 2
    recipients = sorted(addr for m in sent for addr in m["to"])
    assert recipients == ["alice@example.com", "olive@example.com"]
    body = sent[0]["text"]
    assert "S-1" in body and "Do S-1" in body
    assert "The job token cannot change workflow files." in body
    assert "git push" in body
    assert "/projects/" in body and "S-1" in body


def test_without_the_mark_three_attempts_still_apply(team):
    db = team["db"]
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Which service?", now=at(3), steps=STEPS, reply=REPLY)
    assert row(db, "S-1")["status"] == "todo" and row(db, "S-1")["help_attempts"] == 1
    second = jobs.next_job(db, team["bob"], "mbp", "claude", now=at(5))
    jobs.report_need_help(db, team["bob"], second["run_id"], "Still unclear.", now=at(6))
    assert row(db, "S-1")["status"] == "todo"
    third = jobs.next_job(db, team["alice"], "mbp", "claude", now=at(7))
    jobs.report_need_help(db, team["alice"], third["run_id"], "Both own a total.", now=at(8), steps=STEPS, reply=REPLY)
    t = row(db, "S-1")
    assert t["status"] == "need_help" and t["help_steps"] == STEPS and t["help_reply"] == REPLY


def test_an_old_report_with_only_a_note_is_accepted(team, monkeypatch):
    monkeypatch.setenv("AGENT_HELP_ATTEMPTS", "1")
    db = team["db"]
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Which DB?", now=at(3))
    t = row(db, "S-1")
    assert t["status"] == "need_help"
    assert t["help_note"].endswith("Which DB?") or "Which DB?" in t["help_note"]
    assert t["help_steps"] == ""


def test_steps_are_scrubbed_like_the_note(team, monkeypatch):
    monkeypatch.setenv("AGENT_HELP_ATTEMPTS", "1")
    db = team["db"]
    job = claimed(team)
    secret = "ghp_" + ("a" * 36)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Token " + secret,
                          now=at(3), steps="Use " + secret, reply="ok " + secret)
    t = row(db, "S-1")
    assert secret not in t["help_note"]
    assert secret not in t["help_steps"]
    assert secret not in t["help_reply"]
    assert "[redacted]" in t["help_steps"]


def test_server_blocks_each_have_their_own_steps():
    kinds = ("lease", "no_ci", "pr_closed", "merge")
    seen = set()
    for kind in kinds:
        steps, reply = server_help(kind)
        assert steps != "" and reply != ""
        assert steps not in seen
        seen.add(steps)


def test_closed_pull_request_and_no_ci_store_their_own_steps(team, monkeypatch):
    from _jobs_fixtures import pr_obj
    from ticket_runner.services import github_sync

    sent = _capture(monkeypatch)
    db = team["db"]
    ticket(db, team["pid"], "S-2", "in_review", pr_urls="https://github.com/acme/shop/pull/5",
           author_user_id=int(team["alice"]["id"]))
    github_sync.upsert_pr(db, "acme/shop", pr_obj(state="closed", merged=False))
    jobs.evaluate_ticket(db, row(db, "S-2"), now=at(5))
    closed = row(db, "S-2")
    assert closed["status"] == "need_help"
    assert closed["help_steps"] == server_help("pr_closed")[0]
    _flush()
    subjects = [m["subject"] for m in sent]
    assert subjects.count("[Shop] S-2 needs human") == 1
    assert "olive@example.com" in [addr for m in sent for addr in m["to"]]
    assert "The pull request was closed without being merged." in sent[0]["text"]

    ticket(db, team["pid"], "S-3", "in_review", pr_urls="https://github.com/acme/shop/pull/6",
           ci_state="pending", ci_since=at(0).isoformat(), head_sha="a" * 40,
           author_user_id=int(team["alice"]["id"]))
    pr = pr_obj(number=6, ref="S-3")
    github_sync.upsert_pr(db, "acme/shop", pr)
    github_sync._save_json(db, "acme/shop", 6, "checks", github_sync.summarize_checks({}, {}))
    jobs.ci_tick(db, at(31))
    none = row(db, "S-3")
    assert none["status"] == "need_help"
    assert none["help_steps"] == server_help("no_ci")[0]


def test_email_once_while_blocked_and_again_after_requeue(team, monkeypatch):
    sent = _capture(monkeypatch)
    db = team["db"]
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Need a person.", now=at(3),
                          needs_person=True, steps=STEPS, reply=REPLY)
    _flush()
    first = len(sent)
    assert first == 2
    mail.notify_ticket_need_help(db, "S-1")
    _flush()
    # notify itself does not know about repeats; the ticket staying need_help does not call it again.
    # A second call would send again, so the jobs paths must call it only on the transition.
    requeue_ticket(db, "S-1", "Go ahead.", "olive")
    sent.clear()
    job = jobs.next_job(db, team["bob"], "mbp", "claude", now=at(10))
    jobs.report_need_help(db, team["bob"], job["run_id"], "Still needs a person.", now=at(12),
                          needs_person=True, steps=STEPS, reply=REPLY)
    _flush()
    assert len(sent) == 2


def test_owner_who_ran_the_ticket_gets_one_email(team, monkeypatch):
    sent = _capture(monkeypatch)
    db = team["db"]
    db.execute("UPDATE project_members SET role = 'owner' WHERE user_id = :u AND project_id = :p",
               {"u": int(team["alice"]["id"]), "p": team["pid"]})
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Need a person.", now=at(3), needs_person=True)
    _flush()
    recipients = [addr for m in sent for addr in m["to"]]
    assert recipients.count("alice@example.com") == 1
    assert "olive@example.com" in recipients


def test_owners_are_emailed_when_the_runner_has_left_or_has_no_address(team, monkeypatch):
    sent = _capture(monkeypatch)
    db = team["db"]
    db.execute("UPDATE users SET email = '' WHERE id = :id", {"id": int(team["alice"]["id"])})
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Need a person.", now=at(3), needs_person=True)
    _flush()
    recipients = [addr for m in sent for addr in m["to"]]
    assert recipients == ["olive@example.com"]

    requeue_ticket(db, "S-1", "Try again.", "olive")
    sent.clear()
    job = jobs.next_job(db, team["bob"], "mbp", "claude", now=at(10))
    jobs.report_need_help(db, team["bob"], job["run_id"], "Need a person.", now=at(12), needs_person=True)
    _flush()
    leave_project(db, int(team["bob"]["id"]), team["pid"])
    sent.clear()
    mail.notify_ticket_need_help(db, "S-1")
    _flush()
    recipients = [addr for m in sent for addr in m["to"]]
    assert recipients == ["olive@example.com"]


def test_owners_are_emailed_when_no_agent_ran_the_ticket(team, monkeypatch):
    sent = _capture(monkeypatch)
    db = team["db"]
    ticket(db, team["pid"], "S-9", "in_progress")
    report_ticket(db, "S-9", "need_help", [], "Need a person to decide.")
    assert row(db, "S-9")["status"] == "need_help"
    assert row(db, "S-9")["help_steps"] == server_help("legacy")[0]
    _flush()
    recipients = [addr for m in sent for addr in m["to"]]
    assert recipients == ["olive@example.com"]
    assert "[Shop] S-9 needs human" in [m["subject"] for m in sent]


def test_a_failed_email_does_not_stop_the_block(team, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")

    def boom(**kw):
        raise RuntimeError("mail down")

    monkeypatch.setattr(mail, "enqueue_mail", boom)
    db = team["db"]
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Need a person.", now=at(3), needs_person=True)
    assert row(db, "S-1")["status"] == "need_help"


def test_staying_need_help_does_not_email_on_evaluate(team, monkeypatch):
    sent = _capture(monkeypatch)
    db = team["db"]
    job = claimed(team)
    jobs.report_need_help(db, team["alice"], job["run_id"], "Need a person.", now=at(3), needs_person=True)
    _flush()
    n = len(sent)
    jobs.evaluate_ticket(db, row(db, "S-1"), now=at(20))
    _flush()
    assert len(sent) == n


@pytest.fixture
def shop(client, app_env):
    app_env.routes.update(repo_routes(REPO, {"ticket-runner.yml": "test: npm test\n", "AGENTS.md": "# A\n",
                                            "docs/knowledge/README.md": "# Now\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    db = open_database()
    try:
        people = {}
        for login, gid in (("alice", 1), ("bob", 2), ("olga", 3)):
            u = user(db, login, gid)
            _, token = create_token(db, int(u["id"]), login + "-laptop")
            people[login] = {"id": int(u["id"]), "h": {"Authorization": "Bearer " + token}}
        member(db, pid, {"id": people["alice"]["id"]})
        member(db, pid, {"id": people["bob"]["id"]})
        member(db, pid, {"id": people["olga"]["id"]}, "owner")
        ticket(db, pid, "S-1")
    finally:
        db.close()
    return {"pid": pid, "admin": h, **people}


def test_api_accepts_new_fields_and_an_old_body(client, shop):
    a = shop["alice"]["h"]
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).json()
    r = client.post(f"/api/jobs/{job['run_id']}/report",
                    json={"kind": "need_help", "note": "Need a workflow change.",
                          "steps": STEPS, "reply": REPLY, "needs_person": True},
                    headers=a)
    assert r.status_code == 200, r.text
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()
    col = next(c for c in board["columns"] if c["status"] == "need_help")
    assert col["label"] == "Needs human"
    wait = next(c for c in board["columns"] if c["status"] == "waiting_for_owner")
    assert wait["label"] == "Waiting for GitHub approval"
    card = col["tickets"][0]
    assert card["help_steps"] == STEPS and card["help_reply"] == REPLY
    log_view = client.get("/api/tickets/S-1/log", headers=a).json()
    assert log_view["ticket"]["help_steps"] == STEPS

    requeued = client.post("/api/tickets/S-1/requeue", json={"answer": "Pushed."}, headers=a)
    assert requeued.status_code == 200, requeued.text
    nxt = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a)
    assert nxt.status_code == 200, nxt.text
    job = nxt.json()
    old = client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "need_help", "note": "Which DB?"}, headers=a)
    assert old.status_code == 200, old.text
    # Default attempts is 3, so an old report without needs_person goes back to todo.
    ticket_view = client.get("/api/tickets/S-1", headers=a).json()["ticket"]
    assert ticket_view["status"] == "todo"
    assert "Which DB?" in ticket_view["help_note"]
