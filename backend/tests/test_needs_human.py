"""One Needs human column: labels, actions, Ask for changes, filter, sort, emails, public boards."""

from __future__ import annotations

import json

import httpx
import pytest

from _api_fixtures import (  # noqa: F401
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)
from _jobs_fixtures import REPO, at, member, project, row, ticket, user
from ticket_runner.db import open_database
from ticket_runner.services import email as mail
from ticket_runner.services.tickets import (
    approve_human_ticket,
    board_column_key,
    ticket_columns,
)

PR = "https://github.com/acme/shop/pull/9"
WAIT = "Waiting for olga to approve on GitHub: this change touches protected files (cli/trun_cli/main.py)"


def _set(db, key: str, **fields) -> None:
    sets = ", ".join(f"{name} = :{name}" for name in fields)
    db.execute(f"UPDATE tickets SET {sets} WHERE ticket_key = :key", {**fields, "key": key})


def _column(board: dict, status: str) -> dict:
    return next(c for c in board["columns"] if c["status"] == status)


def _card(board: dict, key: str) -> dict:
    for col in board["columns"]:
        for ticket_card in col["tickets"]:
            if ticket_card["key"] == key:
                return ticket_card
    raise AssertionError(key + " is not on the board")


@pytest.fixture
def shop(client):
    h = sign_in(client)
    pid = make_project(client, h, needs_design=False, key_prefix="S")
    approve = client.post(
        f"/api/projects/{pid}/tickets", json={"summary": "Gate", "human_approval": True}, headers=h,
    ).json()["key"]
    github = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Owners"}, headers=h).json()["key"]
    stuck = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Stuck"}, headers=h).json()["key"]
    db = open_database()
    try:
        _set(db, approve, status="human_approval", pr_urls=PR)
        _set(db, github, status="in_review", owner_wait_note=WAIT, pr_urls=PR, ci_state="passed")
        _set(db, stuck, status="need_help", help_note="Need a person.", help_steps="Push the file.",
             blocked_from="in_progress")
    finally:
        db.close()
    return {"h": h, "pid": pid, "approve": approve, "github": github, "stuck": stuck}


def test_one_needs_human_column_holds_all_three_states(client, shop):
    labels = ticket_columns()
    assert list(labels) == [
        "todo", "in_progress", "ready_for_review", "in_review", "need_help", "done",
    ]
    assert labels["need_help"] == "Needs human"
    assert "waiting_for_owner" not in labels
    assert "human_approval" not in labels

    board = client.get(f"/api/projects/{shop['pid']}/board").json()
    statuses = [c["status"] for c in board["columns"]]
    assert statuses == ["todo", "in_progress", "ready_for_review", "in_review", "need_help", "done"]
    col = _column(board, "need_help")
    assert col["label"] == "Needs human"
    assert col["count"] == 3
    keys = {t["key"] for t in col["tickets"]}
    assert keys == {shop["approve"], shop["github"], shop["stuck"]}
    assert all(c["count"] == 0 for c in board["columns"] if c["status"] in ("waiting_for_owner", "human_approval"))


def test_board_column_key_maps_the_three_waits_to_needs_human():
    assert board_column_key({"status": "human_approval"}) == "need_help"
    assert board_column_key({"status": "need_help"}) == "need_help"
    assert board_column_key({"status": "in_review", "owner_wait_note": WAIT}) == "need_help"
    assert board_column_key({"status": "in_review", "owner_wait_note": "", "reviewer_user_id": None}) == "ready_for_review"


def test_each_card_and_ticket_page_show_label_action_next_and_progress(client, shop):
    board = client.get(f"/api/projects/{shop['pid']}/board").json()
    approve = _card(board, shop["approve"])["human_need"]
    github = _card(board, shop["github"])["human_need"]
    stuck = _card(board, shop["stuck"])["human_need"]

    assert approve["kind"] == "approve_work"
    assert approve["label"] == "Approve the work"
    assert "Approve" in approve["action"] and "Ask for changes" in approve["action"]
    assert "CI and agent review" in approve["next"]
    assert "to-do" in approve["next"]
    assert approve["progress"] == "Work finished, not reviewed yet"
    assert approve["move_to_todo"] is False

    assert github["kind"] == "approve_github"
    assert github["label"] == "Approve on GitHub"
    assert "GitHub" in github["action"]
    assert "merged" in github["next"]
    assert github["progress"] == "Reviewed, ready to merge"
    assert github["pr_url"] == PR
    assert github["move_to_todo"] is False

    assert stuck["kind"] == "fix_problem"
    assert stuck["label"] == "Fix a problem"
    assert "Move to to-do" in stuck["action"]
    assert "agent continues" in stuck["next"]
    assert stuck["progress"] == "In progress"
    assert stuck["move_to_todo"] is True

    page = client.get(f"/api/tickets/{shop['github']}").json()["ticket"]["human_need"]
    assert page["label"] == "Approve on GitHub"
    assert page["pr_url"] == PR
    assert page["action"] == github["action"]
    assert page["next"] == github["next"]


def test_move_to_todo_is_only_for_fix_a_problem(client, shop):
    board = client.get(f"/api/projects/{shop['pid']}/board").json()
    assert _card(board, shop["approve"])["human_need"]["move_to_todo"] is False
    assert _card(board, shop["github"])["human_need"]["move_to_todo"] is False
    assert _card(board, shop["stuck"])["human_need"]["move_to_todo"] is True
    for key in (shop["approve"], shop["github"]):
        text = json.dumps(_card(board, key)["human_need"])
        assert "Move to to-do" not in text
        assert "move the ticket" not in text.lower()


def test_ask_for_changes_needs_text_keeps_pr_and_returns_for_approval(client, shop):
    key = shop["approve"]
    empty = client.post(f"/api/tickets/{key}/human-changes", json={"text": "  "}, headers=shop["h"])
    assert empty.status_code == 400
    assert "text" in empty.json()["error"].lower()

    r = client.post(
        f"/api/tickets/{key}/human-changes",
        json={"text": "The title is still wrong."},
        headers=shop["h"],
    )
    assert r.status_code == 200, r.text
    ticket_page = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert ticket_page["status"] == "todo"
    assert "The title is still wrong." in ticket_page["help_note"]
    assert ticket_page["pr_urls"] == [PR]
    assert ticket_page["human_approval"] is True

    db = open_database()
    try:
        _set(db, key, status="in_progress")
        from ticket_runner.services.tickets import ticket_wants_human_approval, load_ticket

        saved = load_ticket(db, key)
        assert ticket_wants_human_approval(db, saved)
        db.execute(
            "UPDATE tickets SET status = 'human_approval' WHERE ticket_key = :k",
            {"k": key},
        )
    finally:
        db.close()
    again = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert again["status"] == "human_approval"
    board = client.get(f"/api/projects/{shop['pid']}/board").json()
    assert _card(board, key)["human_need"]["label"] == "Approve the work"


def test_ask_for_changes_has_the_same_permissions_as_approve(client, shop, monkeypatch):
    member_client = new_client(client)
    mh = login_as(member_client, monkeypatch, "alice", 1)
    join_and_approve(member_client, mh, client, shop["h"], shop["pid"])
    denied = member_client.post(
        f"/api/tickets/{shop['approve']}/human-changes", json={"text": "No."}, headers=mh,
    )
    assert denied.status_code == 403
    approve_denied = member_client.post(
        f"/api/tickets/{shop['approve']}/human-approve", json={}, headers=mh,
    )
    assert approve_denied.status_code == 403

    minted = client.post("/api/tokens", json={"machine": "laptop"}, headers=shop["h"])
    assert minted.status_code == 201, minted.text
    token_client = new_client(client)
    browser = token_client.post(
        f"/api/tickets/{shop['approve']}/human-changes",
        json={"text": "From a token."},
        headers={"Authorization": "Bearer " + minted.json()["token"]},
    )
    assert browser.status_code == 403
    assert "browser" in browser.json()["error"].lower()


def test_column_filters_by_label_and_puts_actionable_tickets_first(client, shop, monkeypatch):
    member_client = new_client(client)
    mh = login_as(member_client, monkeypatch, "bob", 2)
    join_and_approve(member_client, mh, client, shop["h"], shop["pid"])

    filtered = client.get(
        f"/api/projects/{shop['pid']}/tickets",
        params={"column": "need_help", "label": "approve_github"},
    ).json()
    assert [t["key"] for t in filtered["tickets"]] == [shop["github"]]
    assert filtered["count"] == 1

    owner_page = client.get(f"/api/projects/{shop['pid']}/tickets", params={"column": "need_help"}).json()
    owner_keys = [t["key"] for t in owner_page["tickets"]]
    assert set(owner_keys) == {shop["approve"], shop["github"], shop["stuck"]}
    assert all(t["human_need"]["can_act"] for t in owner_page["tickets"])

    member_page = member_client.get(
        f"/api/projects/{shop['pid']}/tickets", params={"column": "need_help"},
    ).json()
    member_cards = member_page["tickets"]
    cannot = [t for t in member_cards if not t["human_need"]["can_act"]]
    can = [t for t in member_cards if t["human_need"]["can_act"]]
    assert cannot  # a member cannot approve the work
    if can:
        last_can = max(member_cards.index(t) for t in can)
        first_cannot = min(member_cards.index(t) for t in cannot)
        assert last_can < first_cannot
    approve = next(t for t in member_cards if t["key"] == shop["approve"])
    assert approve["human_need"]["can_act"] is False
    assert "owner" in approve["human_need"]["who_can_act"].lower()
    github = next(t for t in member_cards if t["key"] == shop["github"])
    assert "olga" in github["human_need"]["who_can_act"].lower()


def test_old_column_names_still_list_the_matching_tickets(client, shop):
    human = client.get(f"/api/projects/{shop['pid']}/tickets", params={"column": "human_approval"}).json()
    assert [t["key"] for t in human["tickets"]] == [shop["approve"]]
    wait = client.get(f"/api/projects/{shop['pid']}/tickets", params={"column": "waiting_for_owner"}).json()
    assert [t["key"] for t in wait["tickets"]] == [shop["github"]]
    stuck = client.get(f"/api/projects/{shop['pid']}/tickets", params={"column": "need_help"}).json()
    assert {t["key"] for t in stuck["tickets"]} == {shop["approve"], shop["github"], shop["stuck"]}
    stored = client.get(f"/api/tickets/{shop['approve']}").json()["ticket"]
    assert stored["status"] == "human_approval"


def test_public_and_share_boards_show_the_column_without_actions(client, shop):
    assert client.put(
        f"/api/projects/{shop['pid']}/public-board", json={"enabled": True}, headers=shop["h"],
    ).status_code == 200
    share = client.post(f"/api/projects/{shop['pid']}/share-link", headers=shop["h"]).json()["share_url"]
    code = share.rsplit("/", 1)[-1]
    anon = new_client(client)
    public = anon.get(f"/api/public/projects/{shop['pid']}/board").json()
    names = [c["name"] for c in public["columns"]]
    assert "Needs human" in names
    assert "Human approval" not in names
    assert "Waiting for GitHub approval" not in names
    col = next(c for c in public["columns"] if c["name"] == "Needs human")
    assert col["count"] == 3
    labels = {t["key"]: t["label"] for t in col["tickets"]}
    assert labels[shop["approve"]] == "Approve the work"
    assert labels[shop["github"]] == "Approve on GitHub"
    assert labels[shop["stuck"]] == "Fix a problem"
    github = next(t for t in col["tickets"] if t["key"] == shop["github"])
    assert github["pr_url"] == PR
    assert github["progress"] == "Reviewed, ready to merge"
    blob = json.dumps(public)
    assert "human-approve" not in blob
    assert "human-changes" not in blob
    for ticket_card in col["tickets"]:
        assert "can_act" not in ticket_card
        assert ticket_card.get("action")
        assert ticket_card.get("next")

    shared = anon.get(f"/api/share/{code}").json()
    shared_col = next(c for c in shared["columns"] if c["name"] == "Needs human")
    assert shared_col["count"] == 3
    page = anon.get(f"/api/share/{code}/tickets/{shop['approve']}").json()
    assert page["status"] == "Needs human"
    assert page["label"] == "Approve the work"
    assert page["progress"] == "Work finished, not reviewed yet"
    assert "Secret" not in json.dumps(page)


def test_emails_use_the_same_labels_and_say_what_happens_next(monkeypatch, pg_database):
    from ticket_runner.db import open_database as open_db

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

    db = open_db(pg_database)
    try:
        pid = project(db)
        olive = user(db, "olive", 21)
        db.execute("UPDATE users SET email = 'olive@example.com' WHERE id = :id", {"id": int(olive["id"])})
        member(db, pid, olive, role="owner")
        ticket(db, pid, "S-1", "human_approval", summary="Gate")
        mail.notify_human_approval(db, pid, "S-1", "Gate")
        ticket(db, pid, "S-2", "in_review", summary="Owners")
        mail.notify_owner_wait(db, pid, "S-2", "Owners", WAIT)
        ticket(db, pid, "S-3", "need_help", summary="Stuck", help_note="Need a person.", help_steps="Push it.")
        mail.notify_ticket_need_help(db, "S-3")
        mail.flush_mail()
    finally:
        db.close()

    bodies = "\n".join(m["text"] + " " + m["subject"] for m in sent)
    assert "Approve the work" in bodies
    assert "Approve on GitHub" in bodies
    assert "Fix a problem" in bodies
    assert "Ask for changes" in bodies
    assert "CI and agent review" in bodies
    assert "merged" in bodies
    assert "Move to to-do" in bodies
    assert "agent continues" in bodies.lower() or "An agent continues" in bodies


def test_github_approval_clears_the_wait_without_a_board_action(pg_database):
    from ticket_runner.db import open_database as open_db
    from ticket_runner.services.tickets import board_column_key as column_of

    db = open_db(pg_database)
    try:
        pid = project(db)
        ticket(db, pid, "S-4", "in_review", owner_wait_note=WAIT, pr_urls=PR)
        assert column_of(row(db, "S-4")) == "need_help"
        db.execute("UPDATE tickets SET owner_wait_note = '' WHERE ticket_key = 'S-4'")
        assert column_of(row(db, "S-4")) == "ready_for_review"
        db.execute("UPDATE tickets SET status = 'done', owner_wait_note = '' WHERE ticket_key = 'S-4'")
        assert column_of(row(db, "S-4")) == "done"
    finally:
        db.close()


def test_approve_still_moves_human_approval_to_review(pg_database):
    from ticket_runner.db import open_database as open_db

    db = open_db(pg_database)
    try:
        pid = project(db)
        ticket(db, pid, "S-5", "human_approval", pr_urls=PR)
        approve_human_ticket(db, "S-5")
        assert row(db, "S-5")["status"] == "in_review"
        assert row(db, "S-5")["pr_urls"] == PR
    finally:
        db.close()
