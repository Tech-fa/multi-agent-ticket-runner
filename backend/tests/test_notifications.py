"""New sign-in, join requests, blocked tickets, and the notification email on a person's profile."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from ticket_runner.db import open_database
from ticket_runner.services import email as mail
from ticket_runner.services.members import leave_project, request_join
from ticket_runner.services.users import confirm_notify_email

from _api_fixtures import (  # noqa: F401
    ADMIN_LOGIN,
    client,
    csrf,
    env,
    github_login,
    identity,
    login_as,
    make_project,
    new_client,
    sign_in,
)
from _jobs_fixtures import member, project, ticket, user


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
def db(pg_database):
    conn = open_database(pg_database)
    yield conn
    conn.close()


def test_first_sign_in_emails_admins_second_does_not(client, monkeypatch):
    sent = _capture(monkeypatch)
    admin = new_client(client)
    login_as(admin, monkeypatch, ADMIN_LOGIN, 1)
    db = open_database()
    try:
        db.execute("UPDATE users SET email = 'boss@example.com' WHERE login = :l", {"l": ADMIN_LOGIN})
    finally:
        db.close()
    _flush()
    sent.clear()

    github_login(new_client(client), monkeypatch, identity("newbie", 900, "New Bee"))
    _flush()
    assert len(sent) == 1
    assert sent[0]["to"] == ["boss@example.com"]
    assert sent[0]["subject"] == "[Ticket runner] New sign-in: newbie"
    assert "newbie" in sent[0]["text"]
    assert "New Bee" in sent[0]["text"]
    assert "https://github.com/newbie" in sent[0]["text"]
    assert "no project yet" in sent[0]["text"]

    sent.clear()
    github_login(new_client(client), monkeypatch, identity("newbie", 900, "New Bee"))
    _flush()
    assert sent == []


def test_refused_sign_in_sends_nothing(client, monkeypatch):
    sent = _capture(monkeypatch)
    monkeypatch.setenv("ALLOWED_GITHUB_LOGINS", "alice")
    github_login(new_client(client), monkeypatch, identity("stranger", 501))
    _flush()
    assert sent == []


def test_break_glass_admin_sends_nothing(client, monkeypatch):
    sent = _capture(monkeypatch)
    sign_in(client)
    _flush()
    assert sent == []


def test_only_admin_signing_in_is_not_emailed(client, monkeypatch):
    sent = _capture(monkeypatch)
    github_login(client, monkeypatch, {**identity(ADMIN_LOGIN, 1), "email": "boss@example.com"})
    _flush()
    # The first admin is the only admin, so nobody else is there to tell, and they are not mailed about themselves.
    assert sent == []


def test_join_request_emails_every_owner(db, monkeypatch):
    sent = _capture(monkeypatch)
    pid = project(db)
    olive = user(db, "olive", 21)
    pat = user(db, "pat", 23)
    db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(olive["id"])})
    db.execute("UPDATE users SET email = 'pat@example.com' WHERE id = :id", {"id": int(pat["id"])})
    member(db, pid, olive, role="owner")
    member(db, pid, pat, role="owner")
    asker = user(db, "sam", 30)
    request_join(db, asker, pid, "Please let me in.")
    _flush()
    assert len(sent) == 1
    assert sorted(sent[0]["to"]) == ["olive@example.com", "pat@example.com"]
    assert sent[0]["subject"] == "[Shop] sam asks to join"
    assert "Please let me in." in sent[0]["text"]
    assert f"/projects/{pid}/settings/members" in sent[0]["text"]


def test_join_request_falls_back_to_admins(db, monkeypatch):
    sent = _capture(monkeypatch)
    pid = project(db)
    owner = user(db, "olive", 21)
    member(db, pid, owner, role="owner")
    admin = user(db, "boss", 1, admin=True)
    db.execute("UPDATE users SET email = 'boss@example.com' WHERE id = :id", {"id": int(admin["id"])})
    asker = user(db, "sam", 30)
    request_join(db, asker, pid, "Hi")
    _flush()
    assert len(sent) == 1
    assert sent[0]["to"] == ["boss@example.com"]
    assert "owners have no email address" in sent[0]["text"]


def test_join_request_not_twice_in_24_hours(db, monkeypatch):
    sent = _capture(monkeypatch)
    pid = project(db)
    owner = user(db, "olive", 21)
    db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(owner["id"])})
    member(db, pid, owner, role="owner")
    asker = user(db, "sam", 30)
    request_join(db, asker, pid, "Hi")
    _flush()
    assert len(sent) == 1
    leave_project(db, int(asker["id"]), pid)
    request_join(db, asker, pid, "Hi again")
    _flush()
    assert len(sent) == 1


def _block(db, pid: int, n: int, prefix: str = "S") -> None:
    for i in range(1, n + 1):
        ticket(db, pid, f"{prefix}-{i}", "need_help", help_note=f"Stuck on {prefix}-{i}\nmore",
               summary=f"Ticket {prefix}-{i}",
               updated_at=(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat())


def test_blocked_alert_thresholds_and_projects(db, monkeypatch):
    sent = _capture(monkeypatch)
    pid = project(db)
    other = project(db, name="Other", repo="acme/other", prefix="O")
    owner = user(db, "olive", 21)
    other_owner = user(db, "pat", 23)
    db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(owner["id"])})
    db.execute("UPDATE users SET email = 'pat@example.com' WHERE id = :id", {"id": int(other_owner["id"])})
    member(db, pid, owner, role="owner")
    member(db, other, other_owner, role="owner")

    _block(db, pid, 5)
    mail.tick_blocked_alerts(db)
    _flush()
    assert sent == []

    ticket(db, pid, "S-6", "need_help", help_note="Sixth\nmore", summary="Ticket S-6",
           updated_at=datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc).isoformat())
    mail.tick_blocked_alerts(db)
    _flush()
    assert len(sent) == 1
    assert sent[0]["to"] == ["olive@example.com"]
    assert sent[0]["subject"] == "[Shop] 6 tickets are blocked"
    assert "S-1" in sent[0]["text"]
    assert "Stuck on S-1" in sent[0]["text"]
    assert f"/projects/{pid}/board" in sent[0]["text"]

    ticket(db, pid, "S-7", "need_help", help_note="Seventh", summary="Ticket S-7")
    mail.tick_blocked_alerts(db)
    _flush()
    assert len(sent) == 1

    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key IN ('S-6', 'S-7')")
    mail.tick_blocked_alerts(db)
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Sixth again' WHERE ticket_key = 'S-6'")
    mail.tick_blocked_alerts(db)
    _flush()
    assert len(sent) == 1

    later = datetime.now(timezone.utc) + timedelta(hours=25)
    # Still above 5 after the within-24h rise: no second email until the count is 5 or lower again.
    mail.tick_blocked_alerts(db, now=later)
    _flush()
    assert len(sent) == 1

    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'S-6'")
    mail.tick_blocked_alerts(db, now=later)
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Sixth later' WHERE ticket_key = 'S-6'")
    mail.tick_blocked_alerts(db, now=later)
    _flush()
    assert len(sent) == 2

    _block(db, other, 6, prefix="O")
    mail.tick_blocked_alerts(db, now=later)
    _flush()
    assert len(sent) == 3
    assert sent[2]["to"] == ["pat@example.com"]
    assert sent[2]["subject"] == "[Other] 6 tickets are blocked"


def test_blocked_alert_not_sent_twice_after_restart(db, monkeypatch, pg_database):
    sent = _capture(monkeypatch)
    pid = project(db)
    owner = user(db, "olive", 21)
    db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(owner["id"])})
    member(db, pid, owner, role="owner")
    _block(db, pid, 6)
    mail.tick_blocked_alerts(db)
    _flush()
    assert len(sent) == 1
    db.close()
    again = open_database(pg_database)
    try:
        mail.tick_blocked_alerts(again)
        _flush()
        assert len(sent) == 1
    finally:
        again.close()


def test_slow_or_failing_send_does_not_delay_sign_in_join_or_tick(client, db, monkeypatch, caplog):
    monkeypatch.setenv("RESEND_API_KEY", "re_secret_key_value")
    monkeypatch.setenv("PUBLIC_URL", "https://tickets.example.com")

    def slow(**kw):
        time.sleep(2)
        raise RuntimeError("resend down re_secret_key_value")

    monkeypatch.setattr(mail, "send_mail", slow)
    admin = new_client(client)
    login_as(admin, monkeypatch, ADMIN_LOGIN, 1)
    db_admin = open_database()
    try:
        db_admin.execute("UPDATE users SET email = 'boss@example.com' WHERE login = :l", {"l": ADMIN_LOGIN})
    finally:
        db_admin.close()

    started = time.monotonic()
    r = github_login(new_client(client), monkeypatch, identity("newbie", 901))
    elapsed = time.monotonic() - started
    assert r.status_code == 303
    assert elapsed < 1.0

    pid = project(db)
    owner = user(db, "olive", 21)
    db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(owner["id"])})
    member(db, pid, owner, role="owner")
    asker = user(db, "sam", 30)
    started = time.monotonic()
    request_join(db, asker, pid, "Hi")
    elapsed = time.monotonic() - started
    assert elapsed < 1.0

    _block(db, pid, 6)
    started = time.monotonic()
    mail.tick_blocked_alerts(db)
    elapsed = time.monotonic() - started
    assert elapsed < 1.0

    with caplog.at_level(logging.WARNING, logger="ticket_runner.email"):
        mail.flush_mail()
    joined = " ".join(r.getMessage() for r in caplog.records)
    assert "re_secret_key_value" not in joined
    assert "resend down" not in joined


def test_send_mail_logs_http_failure_without_key(monkeypatch, caplog):
    monkeypatch.setenv("RESEND_API_KEY", "re_secret_key_value")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "nope"})

    with caplog.at_level(logging.WARNING, logger="ticket_runner.email"):
        mail.send_mail(to=["a@b.com"], subject="Hello", text="secret body text",
                       transport=httpx.MockTransport(handler))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "HTTP 500" in text
    assert "re_secret_key_value" not in text
    assert "secret body text" not in text


def test_notify_email_set_confirmed_expired_kept_and_hidden(client, monkeypatch):
    sent = _capture(monkeypatch)
    headers = login_as(client, monkeypatch, "alice", 101)
    db = open_database()
    try:
        db.execute("UPDATE users SET email = 'alice-gh@example.com' WHERE login = 'alice'")
    finally:
        db.close()

    session = client.get("/api/session").json()
    assert session["github_email"] == "alice-gh@example.com"
    assert session["notify_email"] == ""
    assert session["has_notify_address"] is True

    r = client.post("/api/profile/email", json={"email": "alice-notify@example.com"}, headers=headers)
    assert r.status_code == 200, r.text
    _flush()
    assert any(m["to"] == ["alice-notify@example.com"] for m in sent)
    confirm = next(m for m in sent if m["to"] == ["alice-notify@example.com"])
    token = parse_qs(urlparse(confirm["text"].split("Open this link within 24 hours:\n", 1)[1].split("\n", 1)[0]).query)["token"][0]

    session = client.get("/api/session").json()
    assert session["notify_email"] == ""
    assert session["notify_email_pending"] == "alice-notify@example.com"

    confirmed = client.get("/api/profile/email/confirm", params={"token": token}, follow_redirects=False)
    assert confirmed.status_code == 303
    session = client.get("/api/session").json()
    assert session["notify_email"] == "alice-notify@example.com"

    github_login(new_client(client), monkeypatch, {**identity("alice", 101), "email": "changed@example.com"})
    db = open_database()
    try:
        row = db.execute("SELECT email, notify_email FROM users WHERE login = 'alice'").fetchone()
        assert row["notify_email"] == "alice-notify@example.com"
        assert row["email"] == "changed@example.com"
    finally:
        db.close()

    from ticket_runner.services.users import _notify_token_hash

    db = open_database()
    try:
        db.execute("UPDATE users SET notify_email_pending = 'later@example.com', notify_email_token = :h, "
                   "notify_email_sent_at = :t WHERE login = 'alice'",
                   {"h": _notify_token_hash("expired-token"),
                    "t": (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()})
        with pytest.raises(ValueError, match="expired"):
            confirm_notify_email(db, "expired-token")
        row = db.execute("SELECT notify_email FROM users WHERE login = 'alice'").fetchone()
        assert row["notify_email"] == "alice-notify@example.com"
    finally:
        db.close()

    admin = new_client(client)
    ah = login_as(admin, monkeypatch, ADMIN_LOGIN, 1)
    pid = make_project(admin, ah)
    member_client = new_client(client)
    mh = login_as(member_client, monkeypatch, "bob", 202)
    member_client.post(f"/api/projects/{pid}/join", json={"note": "Hi"}, headers=mh)
    reqs = admin.get("/api/admin/requests").json()["requests"]
    admin.post(f"/api/admin/requests/{reqs[0]['id']}/approve", json={}, headers=ah)
    listed = member_client.get(f"/api/projects/{pid}/members").json()["members"]
    blob = json.dumps(listed)
    assert "alice-notify@example.com" not in blob
    assert "notify_email" not in blob
    other_session = member_client.get("/api/session").json()
    assert other_session.get("notify_email") in ("", None)
    assert "alice-notify@example.com" not in json.dumps(other_session)


def test_owner_addresses_prefer_confirmed_notify_email(db):
    pid = project(db)
    owner = user(db, "olive", 21)
    db.execute("UPDATE users SET email = 'gh@example.com', notify_email = 'notify@example.com' WHERE id = :id",
               {"id": int(owner["id"])})
    member(db, pid, owner, role="owner")
    assert mail.project_owner_addresses(db, pid) == ["notify@example.com"]
    db.execute("UPDATE users SET notify_email = '' WHERE id = :id", {"id": int(owner["id"])})
    assert mail.project_owner_addresses(db, pid) == ["gh@example.com"]


def test_subject_and_note_are_clipped():
    assert "\n" not in mail.mail_subject("Hello\nworld")
    assert len(mail.mail_subject("x" * 150)) == 100
    assert mail.clip_text("n" * 600) == "n" * 500
