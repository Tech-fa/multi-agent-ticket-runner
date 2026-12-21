"""Proposals: a member's ticket and requirement changes wait for an owner, who approves, edits then approves, or
rejects them. Also the ticket history (events)."""

from __future__ import annotations

import json
import os

import pytest

from ticket_runner.db import open_database

from _api_fixtures import (  # noqa: F401 (fixtures)
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)
from _core_fixtures import sample_work_items

SENT = "Sent to the project owners for approval."


@pytest.fixture
def team(client, monkeypatch):
    """Alpha with one ticket A-1 and requirement FR-01. Olive owns it; Alice and Max are members."""
    admin = client
    ah = sign_in(admin)
    pid = make_project(admin, ah, name="Alpha", key_prefix="A")
    olive, alice, max_ = new_client(client), new_client(client), new_client(client)
    oh = login_as(olive, monkeypatch, "olive", 21)
    alh = login_as(alice, monkeypatch, "alice", 22)
    mh = login_as(max_, monkeypatch, "max", 23)
    join_and_approve(olive, oh, admin, ah, pid, role="owner")
    alice_id = join_and_approve(alice, alh, admin, ah, pid)
    join_and_approve(max_, mh, admin, ah, pid)
    r = olive.post(f"/api/projects/{pid}/tickets", json={"summary": "First"}, headers=oh)
    assert r.status_code == 201, r.text
    r = olive.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "It works."}, headers=oh)
    assert r.status_code == 201 and r.json()["id"] == "FR-01", r.text
    return {"admin": (admin, ah), "olive": (olive, oh), "alice": (alice, alh), "max": (max_, mh), "pid": pid,
            "alice_id": alice_id}


def board_keys(c, pid) -> dict[str, str]:
    data = c.get(f"/api/projects/{pid}/board").json()
    return {t["key"]: t["status"] for col in data["columns"] for t in col["tickets"]}


def sql(statement: str, params: dict | None = None) -> None:
    db = open_database()
    try:
        db.execute(statement, params or {})
    finally:
        db.close()


def approve(c, h, pid_or_id: int, **body):
    return c.post(f"/api/proposals/{pid_or_id}/approve", json=body, headers=h)


# --- members propose, the board does not change ----------------------------------------------------

def test_member_ticket_writes_become_proposals_and_the_board_is_unchanged(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    before = board_keys(olive, pid)
    sql("UPDATE tickets SET status = 'need_help', help_note = 'Which colour?' WHERE ticket_key = 'A-1'")

    r = alice.post(f"/api/projects/{pid}/tickets", json={"summary": "New idea", "reason": "Found while testing."}, headers=alh)
    assert r.status_code == 202 and r.json()["notice"] == SENT
    created = r.json()["proposal"]
    assert created["kind"] == "ticket_create" and created["status"] == "pending" and created["via"] == "web"
    assert created["reason"] == "Found while testing." and created["proposer"]["login"] == "alice"
    assert {"field": "summary", "label": "Title", "value": "New idea"} in created["fields"]

    r = alice.put("/api/tickets/A-1", json={"summary": "First, renamed"}, headers=alh)
    assert r.status_code == 202 and r.json()["proposal"]["kind"] == "ticket_edit"
    diff = r.json()["proposal"]["diff"]
    assert {"field": "summary", "label": "Title", "old": "First", "new": "First, renamed"} in diff
    r = alice.delete("/api/tickets/A-1?confirm=yes&reason=Duplicate", headers=alh)
    assert r.status_code == 202 and r.json()["proposal"]["reason"] == "Duplicate"
    # Delete still needs the tick, like the direct path.
    r = alice.delete("/api/tickets/A-1", headers=alh)
    assert r.status_code == 400 and r.json()["error"] == "Tick the box to delete the ticket."

    after = board_keys(olive, pid)
    assert set(after) == set(before) == {"A-1"} and after["A-1"] == "need_help"
    assert olive.get("/api/tickets/A-1").json()["ticket"]["summary"] == "First"
    board = olive.get(f"/api/projects/{pid}/board").json()
    assert board["pending_proposals"] == 3 and board["can_propose"] is False
    member_board = alice.get(f"/api/projects/{pid}/board").json()
    assert member_board["pending_proposals"] is None and member_board["can_propose"] is True
    listed = olive.get("/api/projects").json()["projects"][0]
    assert listed["pending_proposals"] == 3

    # A blocked ticket is no proposal: an owner (or whoever's agent ran it; nobody's here) answers it at once.
    r = alice.post("/api/tickets/A-1/requeue", json={"answer": "Blue."}, headers=alh)
    assert r.status_code == 403 and r.json()["error"] == "Only a project owner can answer it."
    r = olive.post("/api/tickets/A-1/requeue", json={"answer": "Blue."}, headers=oh)
    assert r.status_code == 200, r.text
    got = olive.get("/api/tickets/A-1").json()["ticket"]
    assert got["status"] == "todo" and got["help_note"] == "Which colour?\n\nDetails from olive: Blue."
    assert olive.get(f"/api/projects/{pid}/board").json()["pending_proposals"] == 3


def test_invalid_proposal_is_refused_with_the_direct_paths_message(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    cases = [
        ("post", f"/api/projects/{pid}/tickets", {"summary": ""}),
        ("post", f"/api/projects/{pid}/tickets", {"summary": "x", "depends_on": ["A-99"]}),
        ("put", "/api/tickets/A-1", {"summary": "x", "phase": "abc"}),
        ("post", f"/api/projects/{pid}/requirements", {"kind": "nope", "text": "x"}),
        ("put", f"/api/projects/{pid}/requirements/FR-01", {"kind": "functional", "text": ""}),
        ("put", f"/api/projects/{pid}/requirements/FR-77", {"kind": "functional", "text": "y"}),
    ]
    for method, path, body in cases:
        direct = getattr(olive, method)(path, json=body, headers=oh)
        proposed = getattr(alice, method)(path, json=body, headers=alh)
        assert direct.status_code == 400, (path, direct.text)
        assert proposed.status_code == 400 and proposed.json()["error"] == direct.json()["error"], (path, proposed.text)
    assert olive.get(f"/api/projects/{pid}/proposals").json()["proposals"] == []
    # The dry run left nothing behind: the next ticket still gets the next number.
    assert olive.post(f"/api/projects/{pid}/tickets", json={"summary": "Second"}, headers=oh).json()["key"] == "A-2"


# --- approving -------------------------------------------------------------------------------------

def test_owner_approves_a_create_and_the_result_key_is_stored(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    pr = alice.post(f"/api/projects/{pid}/tickets", json={"summary": "From Alice", "depends_on": ["A-1"]}, headers=alh).json()["proposal"]
    r = approve(olive, oh, pr["id"], note="Good one.")
    assert r.status_code == 200, r.text
    out = r.json()["proposal"]
    assert out["status"] == "approved" and out["result"]["key"] == "A-2" and out["decision_note"] == "Good one."
    assert out["decided_by"]["login"] == "olive" and r.json()["notice"] == "Approved. Added A-2."
    ticket = olive.get("/api/tickets/A-2").json()["ticket"]
    assert ticket["summary"] == "From Alice" and ticket["depends_on"] == ["A-1"]
    assert approve(olive, oh, pr["id"]).json()["error"] == "This proposal is already approved."


def test_edit_then_approve_applies_the_edited_payload(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    pr = alice.put("/api/tickets/A-1", json={"summary": "Alice's title", "description": "Long text."}, headers=alh).json()["proposal"]
    edited = {**pr["payload"], "summary": "Olive's title"}
    r = approve(olive, oh, pr["id"], payload=edited)
    assert r.status_code == 200, r.text
    assert r.json()["proposal"]["result"]["edited"] is True
    ticket = olive.get("/api/tickets/A-1").json()["ticket"]
    assert ticket["summary"] == "Olive's title" and ticket["description"] == "Long text."
    # An edited payload is checked too.
    pr = alice.post(f"/api/projects/{pid}/tickets", json={"summary": "Fine"}, headers=alh).json()["proposal"]
    r = approve(olive, oh, pr["id"], payload={**pr["payload"], "summary": ""})
    assert r.status_code == 400 and r.json()["error"] == "A ticket needs a title."
    assert olive.get(f"/api/proposals/{pr['id']}").json()["proposal"]["status"] == "pending"


def test_reject_keeps_the_note_and_deletes_staged_files(team, env):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    r = alice.post(f"/api/projects/{pid}/tickets", data={"data": json.dumps({"summary": "With a file"})},
                   files=[("files", ("notes.txt", b"hello", "text/plain"))], headers=alh)
    assert r.status_code == 202, r.text
    pr = r.json()["proposal"]
    assert pr["files"] == [{"filename": "notes.txt", "size": 5}]
    from ticket_runner.services.proposals import proposal_dir

    assert os.path.isfile(proposal_dir(pr["id"]) + "/0")
    r = olive.post(f"/api/proposals/{pr['id']}/reject", json={"note": "Not now."}, headers=oh)
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "rejected"
    assert not os.path.exists(proposal_dir(pr["id"]))
    mine = alice.get("/api/me/proposals").json()["proposals"]
    assert mine[0]["status"] == "rejected" and mine[0]["decision_note"] == "Not now."


def test_staged_files_move_into_attachments_on_approval(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    r = alice.put("/api/tickets/A-1", data={"data": json.dumps({"summary": "First"})},
                  files=[("files", ("a.txt", b"aaa", "text/plain")), ("files", ("b.txt", b"bb", "text/plain"))], headers=alh)
    assert r.status_code == 202, r.text
    pr = r.json()["proposal"]
    assert olive.get("/api/tickets/A-1").json()["ticket"]["files"] == []
    r = approve(olive, oh, pr["id"])
    assert r.status_code == 200, r.text
    files = olive.get("/api/tickets/A-1").json()["ticket"]["files"]
    assert [f["filename"] for f in files] == ["a.txt", "b.txt"]
    assert olive.get(files[0]["url"]).content == b"aaa"
    from ticket_runner.services.proposals import proposal_dir

    assert not os.path.exists(proposal_dir(pr["id"]))


def test_file_limits_apply_at_submit(team):
    alice, alh = team["alice"]
    pid = team["pid"]
    r = alice.post(f"/api/projects/{pid}/tickets", data={"data": json.dumps({"summary": "x"})},
                   files=[("files", ("e.txt", b"", "text/plain"))], headers=alh)
    assert r.status_code == 400 and r.json()["error"] == "The file is empty."
    many = [("files", (f"f{i}.txt", b"x", "text/plain")) for i in range(11)]
    r = alice.post(f"/api/projects/{pid}/tickets", data={"data": json.dumps({"summary": "x"})}, files=many, headers=alh)
    assert r.status_code == 400 and r.json()["error"] == "A ticket can have 10 files."


def test_withdraw_only_by_the_proposer_and_only_while_pending(team):
    alice, alh = team["alice"]
    max_, mh = team["max"]
    olive, oh = team["olive"]
    pid = team["pid"]
    pr = alice.post(f"/api/projects/{pid}/tickets", json={"summary": "Maybe"}, headers=alh).json()["proposal"]
    # Max cannot even see it; Olive (owner) can, but cannot withdraw it.
    assert max_.post(f"/api/proposals/{pr['id']}/withdraw", headers=mh).status_code == 404
    r = olive.post(f"/api/proposals/{pr['id']}/withdraw", headers=oh)
    assert r.status_code == 403 and r.json()["error"] == "Only the person who proposed it can withdraw it."
    r = alice.post(f"/api/proposals/{pr['id']}/withdraw", headers=alh)
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "withdrawn"
    r = alice.post(f"/api/proposals/{pr['id']}/withdraw", headers=alh)
    assert r.status_code == 400 and r.json()["error"] == "This proposal is already withdrawn."
    assert approve(olive, oh, pr["id"]).status_code == 400


# --- stale, re-validation and the in-progress guard -----------------------------------------------

def test_a_stale_edit_needs_force(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pr = alice.put("/api/tickets/A-1", json={"summary": "Alice's"}, headers=alh).json()["proposal"]
    assert pr["stale"] is False
    assert olive.put("/api/tickets/A-1", json={"summary": "Olive changed it"}, headers=oh).status_code == 200
    shown = olive.get(f"/api/proposals/{pr['id']}").json()["proposal"]
    assert shown["stale"] is True and shown["current"]["input"]["summary"] == "Olive changed it"
    assert {"field": "summary", "label": "Title", "old": "Olive changed it", "new": "Alice's"} in shown["diff"]
    r = approve(olive, oh, pr["id"])
    assert r.status_code == 409 and r.json()["stale"] is True
    assert r.json()["current"]["input"]["summary"] == "Olive changed it"
    assert olive.get("/api/tickets/A-1").json()["ticket"]["summary"] == "Olive changed it"
    r = approve(olive, oh, pr["id"], force=True)
    assert r.status_code == 200, r.text
    assert olive.get("/api/tickets/A-1").json()["ticket"]["summary"] == "Alice's"


def test_approval_revalidates_and_applies_nothing_on_error(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    olive.post(f"/api/projects/{pid}/tickets", json={"summary": "Dependency"}, headers=oh)  # A-2
    pr = alice.post(f"/api/projects/{pid}/tickets", json={"summary": "Needs A-2", "depends_on": ["A-2"]}, headers=alh).json()["proposal"]
    assert olive.delete("/api/tickets/A-2?confirm=yes", headers=oh).status_code == 200
    r = approve(olive, oh, pr["id"])
    assert r.status_code == 400 and r.json()["error"] == "A-2 is not a ticket."
    assert set(board_keys(olive, pid)) == {"A-1"}
    assert olive.get(f"/api/proposals/{pr['id']}").json()["proposal"]["status"] == "pending"


def test_proposals_never_touch_an_in_progress_ticket(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pr = alice.put("/api/tickets/A-1", json={"summary": "Changed"}, headers=alh).json()["proposal"]
    sql("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'A-1'")
    from ticket_runner.services.proposals import IN_PROGRESS

    for method, path, body in (("put", "/api/tickets/A-1", {"summary": "Again"}),):
        r = getattr(alice, method)(path, json=body, headers=alh)
        assert r.status_code == 400 and r.json()["error"] == IN_PROGRESS, path
    r = alice.delete("/api/tickets/A-1?confirm=yes", headers=alh)
    assert r.status_code == 400 and r.json()["error"] == IN_PROGRESS
    r = approve(olive, oh, pr["id"], force=True)
    assert r.status_code == 400 and r.json()["error"] == IN_PROGRESS
    assert olive.get("/api/tickets/A-1").json()["ticket"]["summary"] == "First"


# --- requirements, import, drafts -------------------------------------------------------------------

def test_requirement_proposals_and_the_delete_only_when_unused_rule(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    add = alice.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "Fast.", "priority": "must"}, headers=alh)
    assert add.status_code == 202, add.text
    edit = alice.put(f"/api/projects/{pid}/requirements/FR-01", json={"kind": "functional", "text": "It works well."}, headers=alh)
    assert edit.status_code == 202
    assert {"field": "text", "label": "Text", "old": "It works.", "new": "It works well."} in edit.json()["proposal"]["diff"]
    delete = alice.delete(f"/api/projects/{pid}/requirements/FR-01", headers=alh)
    assert delete.status_code == 202
    rows = {r["id"] for r in olive.get(f"/api/projects/{pid}/requirements").json()["rows"]}
    assert rows == {"FR-01"}

    r = approve(olive, oh, add.json()["proposal"]["id"])
    assert r.status_code == 200 and r.json()["proposal"]["result"]["id"] == "FR-02"
    assert approve(olive, oh, edit.json()["proposal"]["id"]).status_code == 200
    req = {r["id"]: r for r in olive.get(f"/api/projects/{pid}/requirements").json()["rows"]}
    assert req["FR-01"]["requirement"]["text"] == "It works well." and req["FR-02"]["requirement"]["text"] == "Fast."

    # FR-01 is now listed by a ticket: the delete is refused at approval, with the direct path's message.
    assert olive.put("/api/tickets/A-1", json={"summary": "First", "requirements": "FR-01"}, headers=oh).status_code == 200
    r = approve(olive, oh, delete.json()["proposal"]["id"], force=True)
    assert r.status_code == 400 and r.json()["error"] == "FR-01 is delivered by A-1. Remove it from those tickets first."
    assert olive.put("/api/tickets/A-1", json={"summary": "First", "requirements": ""}, headers=oh).status_code == 200
    r = approve(olive, oh, delete.json()["proposal"]["id"], force=True)
    assert r.status_code == 200, r.text
    assert {r["id"] for r in olive.get(f"/api/projects/{pid}/requirements").json()["rows"]} == {"FR-02"}


def test_import_proposal_applies_the_whole_document_or_nothing(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    doc = sample_work_items()
    raw = json.dumps(doc).encode()
    r = alice.post(f"/api/projects/{pid}/import", files={"work_items": ("w.json", raw, "application/json")},
                   data={"reason": "The new plan."}, headers=alh)
    assert r.status_code == 202, r.text
    pr = r.json()["proposal"]
    assert pr["kind"] == "import" and pr["reason"] == "The new plan."
    assert pr["payload"]["summary"]["work_items"] == len(doc["work_items"])
    # Check-only still just checks, for a member too.
    r = alice.post(f"/api/projects/{pid}/import?check=1", files={"work_items": ("w.json", raw, "application/json")}, headers=alh)
    assert r.status_code == 200 and r.json()["checked"] is True
    assert set(board_keys(olive, pid)) == {"A-1"}

    # A failure after the import wrote everything rolls all of it back.
    from ticket_runner.services import workitems

    real = workitems.import_work_items

    def failing(db, d, project_id=0):
        real(db, d, project_id)
        raise ValueError("Boom after writing.")

    workitems.import_work_items = failing
    try:
        r = approve(olive, oh, pr["id"])
    finally:
        workitems.import_work_items = real
    assert r.status_code == 400 and r.json()["error"] == "Boom after writing."
    assert set(board_keys(olive, pid)) == {"A-1"}

    r = approve(olive, oh, pr["id"])
    assert r.status_code == 200, r.text
    assert len(r.json()["proposal"]["result"]["import"]["created"]) == len(doc["work_items"])
    assert len(board_keys(olive, pid)) == 1 + len(doc["work_items"])


def test_draft_queue_proposal_queues_the_draft_on_approval(team, tmp_path):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pid = team["pid"]
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    sql("UPDATE projects SET directory = :d WHERE id = :id", {"d": str(checkout), "id": pid})
    r = alice.post(f"/api/projects/{pid}/drafts", json={"ids": ["FR-01"], "note": "Small."}, headers=alh)
    assert r.status_code == 202, r.text
    assert olive.get(f"/api/projects/{pid}/requirements").json()["drafts"] == []
    r = approve(olive, oh, r.json()["proposal"]["id"])
    assert r.status_code == 200, r.text
    drafts = olive.get(f"/api/projects/{pid}/requirements").json()["drafts"]
    assert len(drafts) == 1 and drafts[0]["requirement_ids"] == ["FR-01"] and drafts[0]["note"] == "Small."
    assert drafts[0]["id"] == r.json()["proposal"]["result"]["draft_id"]
    # Accepting or discarding drafts stays with the owners.
    r = alice.post(f"/api/projects/{pid}/drafts/{drafts[0]['id']}/discard", headers=alh)
    assert r.status_code == 403 and r.json()["error"] == "Only a project owner can do this."


# --- who sees and decides -------------------------------------------------------------------------

def test_bearer_requests_are_via_agent_with_from_ticket(team, client):
    alice, alh = team["alice"]
    pid = team["pid"]
    token = alice.post("/api/tokens", json={"machine": "laptop"}, headers=alh).json()["token"]
    from fastapi.testclient import TestClient

    cli = TestClient(client.app)
    r = cli.post(f"/api/projects/{pid}/tickets", json={"summary": "Follow-up", "from_ticket": "A-1", "reason": "Out of scope."},
                 headers={"Authorization": "Bearer " + token})
    assert r.status_code == 202, r.text
    pr = r.json()["proposal"]
    assert pr["via"] == "agent" and pr["from_ticket"] == "A-1"
    r = cli.post(f"/api/projects/{pid}/tickets", json={"summary": "x", "from_ticket": "A-99"}, headers={"Authorization": "Bearer " + token})
    assert r.status_code == 400 and r.json()["error"] == "A-99 is not a ticket in this project."


def test_members_see_only_their_own_and_cannot_decide(team):
    alice, alh = team["alice"]
    max_, mh = team["max"]
    olive, oh = team["olive"]
    admin, ah = team["admin"]
    pid = team["pid"]
    a = alice.post(f"/api/projects/{pid}/tickets", json={"summary": "Alice's"}, headers=alh).json()["proposal"]
    m = max_.post(f"/api/projects/{pid}/tickets", json={"summary": "Max's"}, headers=mh).json()["proposal"]
    assert [p["id"] for p in alice.get(f"/api/projects/{pid}/proposals").json()["proposals"]] == [a["id"]]
    assert [p["id"] for p in olive.get(f"/api/projects/{pid}/proposals").json()["proposals"]] == [m["id"], a["id"]]
    assert [p["id"] for p in admin.get(f"/api/projects/{pid}/proposals?status=pending").json()["proposals"]] == [m["id"], a["id"]]
    assert olive.get(f"/api/projects/{pid}/proposals?status=approved").json()["proposals"] == []
    assert [p["id"] for p in max_.get("/api/me/proposals").json()["proposals"]] == [m["id"]]
    assert alice.get(f"/api/proposals/{m['id']}").status_code == 404
    for who, h in ((alice, alh), (max_, mh)):
        r = approve(who, h, a["id"])
        assert r.status_code == 403 and r.json()["error"] == "Only a project owner can do this."
        r = who.post(f"/api/proposals/{a['id']}/reject", json={"note": "no"}, headers=h)
        assert r.status_code == 403
    assert approve(admin, ah, a["id"]).status_code == 200


def test_events_and_ticket_history(team):
    alice, alh = team["alice"]
    olive, oh = team["olive"]
    pr = alice.put("/api/tickets/A-1", json={"summary": "Better", "reason": "Clearer."}, headers=alh).json()["proposal"]
    assert approve(olive, oh, pr["id"]).status_code == 200
    assert olive.put("/api/tickets/A-1", json={"summary": "Best"}, headers=oh).status_code == 200
    history = alice.get("/api/tickets/A-1/history").json()["events"]
    kinds = [(e["kind"], e["user"]["login"]) for e in history]
    assert kinds == [("ticket_created", "olive"), ("proposal_created", "alice"), ("proposal_approved", "olive"),
                     ("ticket_edited", "olive"), ("ticket_edited", "olive")]
    assert history[1]["detail"]["proposal"] == pr["id"] and history[3]["detail"]["proposal"] == pr["id"]
    db = open_database()
    try:
        kinds = [r["kind"] for r in db.execute("SELECT kind FROM events WHERE ticket_key = '' ORDER BY id").fetchall()]
    finally:
        db.close()
    assert kinds == ["requirement_added"]
    # A deleted ticket has no history page.
    assert olive.delete("/api/tickets/A-1?confirm=yes", headers=oh).status_code == 200
    assert alice.get("/api/tickets/A-1/history").status_code == 404


# --- service-level checks ---------------------------------------------------------------------------

def test_transaction_nests_as_a_savepoint():
    from ticket_runner.db import memory_db, transaction

    db = memory_db()
    db.execute("BEGIN")
    with pytest.raises(ValueError):
        with transaction(db):
            db.execute("INSERT INTO ticket_seq (id, n) VALUES (1, 5)")
            raise ValueError("x")
    assert db.in_transaction
    with transaction(db):
        db.execute("INSERT INTO ticket_seq (id, n) VALUES (1, 7)")
    db.execute("ROLLBACK")
    assert db.execute("SELECT COUNT(*) AS n FROM ticket_seq").fetchone()["n"] == 0
