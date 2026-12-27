"""The JSON API that replaces the PHP pages (ticket_runner/api)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ticket_runner.db import open_database

from _api_fixtures import client, csrf, env, make_project, sign_in  # noqa: F401 (fixtures)
from _core_fixtures import sample_with_requirements, sample_work_items

REPO_ROOT = Path(__file__).resolve().parents[2]
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def test_login_is_required(client):
    state = client.get("/api/session").json()
    assert state["signed_in"] is False and len(state["csrf"]) == 32 and state["configured"] is True
    for path in ("/api/projects", "/api/projects/1/board", "/api/projects/1/tickets?column=todo", "/api/files/1",
                 "/api/projects/1/map", "/api/projects/1/requirements", "/api/tickets/A-1", "/api/projects/1/style-page"):
        r = client.get(path)
        assert r.status_code == 401, path
        assert r.json() == {"error": "Sign in first."}
    r = client.get("/api/session")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "same-origin"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    first = TestClient(client.app).get("/api/session").headers["set-cookie"]
    assert "HttpOnly" in first and "SameSite=Lax" in first and "Secure" not in first
    secure = TestClient(client.app).get("/api/session", headers={"X-Forwarded-Proto": "https"}).headers["set-cookie"]
    assert "Secure" in secure


def test_wrong_password_is_refused(client):
    token = csrf(client)
    for username, password in (("u", "wrong"), ("x", "p"), ("", "")):
        r = client.post("/api/session/login", json={"username": username, "password": password}, headers={"X-CSRF-Token": token})
        assert r.status_code == 401 and r.json()["error"] == "Invalid login."
    assert client.get("/api/session").json()["signed_in"] is False
    assert client.get("/api/projects").status_code == 401
    # A tampered cookie is not a session.
    h = sign_in(client)
    value = client.cookies.get("os_ticket_runner")
    client.cookies.set("os_ticket_runner", value[:-2] + ("AA" if not value.endswith("AA") else "BB"))
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/projects", json={"name": "Alpha"}, headers=h).status_code == 401


def test_csrf_is_checked_on_every_change(client):
    r = client.post("/api/session/login", json={"username": "u", "password": "p"})
    assert r.status_code == 403 and r.json()["error"] == "The form expired. Try again."
    h = sign_in(client)
    assert client.post("/api/projects", json={"name": "Alpha"}).status_code == 403
    assert client.post("/api/projects", json={"name": "Alpha"}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.get("/api/projects").json()["projects"] == []
    assert client.post("/api/projects", json={"name": "Alpha"}, headers=h).status_code == 201
    r = client.post("/api/session/logout", headers=h)
    assert r.status_code == 200 and r.json()["signed_in"] is False
    assert client.get("/api/projects").status_code == 401


def test_project_and_ticket_lifecycle(client):
    h = sign_in(client)
    pid = make_project(client, h, auto_approve=True, parallel="3")
    listed = client.get("/api/projects").json()
    assert listed["current_id"] == pid and listed["projects"][0]["name"] == "Alpha"
    assert listed["projects"][0]["auto_approve"] is True and listed["projects"][0]["parallel"] == 3
    assert client.post("/api/projects", json={"name": ""}, headers=h).status_code == 400
    assert client.get("/api/projects/999").status_code == 404

    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["documents"] == []
    r = client.put(f"/api/projects/{pid}", json={"name": "Alpha 2", "auto_approve": False, "parallel": 2}, headers=h)
    assert r.status_code == 200 and r.json()["project"]["name"] == "Alpha 2" and r.json()["project"]["auto_approve"] is False
    assert client.put(f"/api/projects/{pid}/parallel", json={"parallel": "9"}, headers=h).status_code == 400
    assert client.put(f"/api/projects/{pid}/parallel", json={"parallel": "4"}, headers=h).json()["project"]["parallel"] == 4
    assert client.put(f"/api/projects/{pid}/auto-approve", json={"auto_approve": True}, headers=h).json()["project"]["auto_approve"]

    refused = client.post(f"/api/projects/{pid}/documents", json={"role": "knowledge", "title": "Glossary", "body": "Words."}, headers=h)
    assert refused.status_code == 400
    from ticket_runner.db import open_database
    from ticket_runner.services.projects import save_project_document

    db = open_database()
    doc_id = save_project_document(db, pid, 0, "knowledge", "Glossary", "Words.")
    db.close()
    listed = client.get(f"/api/projects/{pid}").json()["documents"]
    assert listed[0]["title"] == "Glossary" and listed[0]["agents_read"] is False
    assert client.put(f"/api/projects/{pid}/documents/{doc_id}", json={"role": "skill", "title": "G2", "body": "B"}, headers=h).status_code == 200
    assert client.delete(f"/api/projects/{pid}/documents/{doc_id}", headers=h).json()["error"] == "Tick the box to delete the document."
    assert client.delete(f"/api/projects/{pid}/documents/{doc_id}?confirm=yes", headers=h).status_code == 200

    assert client.get(f"/api/projects/{pid}/style-page").status_code == 404
    assert client.put(f"/api/projects/{pid}/style", json={"style": "<h1>Look</h1><script>1</script>"}, headers=h).status_code == 200
    page = client.get(f"/api/projects/{pid}/style-page")
    assert page.status_code == 200 and page.text.startswith("<h1>Look</h1>")
    assert page.headers["content-security-policy"].startswith("sandbox allow-scripts; default-src 'none'")
    assert page.headers["x-frame-options"] == "SAMEORIGIN" and page.headers["referrer-policy"] == "no-referrer"
    assert client.delete(f"/api/projects/{pid}/style", headers=h).json()["notice"] == "Removed the style page."

    # Create from the full form.
    form = {
        "summary": "First ticket", "description": "Do it.", "priority": "must", "estimate": "1.5", "phase": "2",
        "scope_in": "One\nTwo", "dod": "Tests pass",
        "criteria": [{"id": "AC-1", "criterion": "Given x, then y.", "verification": "unit", "threshold": "100%", "covers": ""}],
        "metrics": [{"name": "Speed", "target": "< 1 s", "how": "timer"}],
    }
    r = client.post(f"/api/projects/{pid}/tickets", json=form, headers=h)
    assert r.status_code == 201, r.text
    first = r.json()["key"]
    assert first == "A-1" and r.json()["notice"] == "Added A-1."
    bad = client.post(f"/api/projects/{pid}/tickets", json={"summary": ""}, headers=h)
    assert bad.status_code == 400 and bad.json()["error"]
    second = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Second", "depends_on": [first]}, headers=h).json()["key"]

    got = client.get(f"/api/tickets/{first}").json()
    assert got["editable"] and got["input"]["summary"] == "First ticket" and got["input"]["estimate"] == "1.5"
    assert got["input"]["criteria"][0]["id"] == "AC-1" and got["input"]["metrics"][0]["name"] == "Speed"
    assert got["ticket"]["spec"]["scope"]["in"] == ["One", "Two"]
    assert client.get("/api/tickets/NOPE-1").status_code == 404

    edited = dict(got["input"], summary="First, edited")
    assert client.put(f"/api/tickets/{first}", json=edited, headers=h).status_code == 200
    assert client.get(f"/api/tickets/{first}").json()["ticket"]["summary"] == "First, edited"

    # Testing needs and instructions: optional, kept when a form leaves them out, refused when unknown.
    tested = dict(client.get(f"/api/tickets/{first}").json()["input"], test_needs=["browser"],
                  test_instructions="Open the board and drag A-1.")
    assert client.put(f"/api/tickets/{first}", json=tested, headers=h).status_code == 200
    got = client.get(f"/api/tickets/{first}").json()
    assert got["ticket"]["test_needs"] == ["browser"] and got["input"]["test_instructions"] == "Open the board and drag A-1."
    without = {k: v for k, v in got["input"].items() if k not in ("test_needs", "test_instructions")}
    assert client.put(f"/api/tickets/{first}", json=without, headers=h).status_code == 200
    assert client.get(f"/api/tickets/{first}").json()["input"]["test_needs"] == ["browser"]
    bad_need = client.put(f"/api/tickets/{first}", json=dict(got["input"], test_needs=["teleport"]), headers=h)
    assert bad_need.status_code == 400 and "teleport" in bad_need.json()["error"]

    form_new = client.get(f"/api/projects/{pid}/ticket-form?bug_of={first}").json()
    assert [n["id"] for n in form_new["options"]["test_needs"]] == ["browser", "desktop", "mobile"]
    assert form_new["input"]["bug_of"] == first and form_new["input"]["summary"] == "Bug in A-1: "

    board = client.get(f"/api/projects/{pid}/board").json()
    assert [c["status"] for c in board["columns"]] == [
        "todo", "in_progress", "ready_for_review", "in_review", "waiting_for_owner", "human_approval", "need_help", "done",
    ]
    todo = board["columns"][0]["tickets"]
    assert [t["key"] for t in todo] == [first, second]
    assert todo[1]["blockers"] == [{"key": first, "status": "todo"}]
    assert todo[0]["can_move_up"] is False and todo[0]["can_move_down"] is True
    assert board["directory_missing"] is True and board["project"]["name"] == "Alpha 2"

    r = client.post(f"/api/tickets/{second}/move", json={"direction": "up"}, headers=h)
    assert r.status_code == 200
    todo = client.get(f"/api/projects/{pid}/board").json()["columns"][0]["tickets"]
    assert [t["key"] for t in todo] == [second, first]
    assert client.post(f"/api/tickets/{second}/move", json={"direction": "place", "position": "x"}, headers=h).json()["error"] == \
        "Position must be a whole number."
    assert client.post(f"/api/tickets/{second}/move", json={"direction": "place", "position": 2}, headers=h).status_code == 200
    assert [t["key"] for t in client.get(f"/api/projects/{pid}/board").json()["columns"][0]["tickets"]] == [first, second]

    assert client.post(f"/api/tickets/{first}/requeue", json={"answer": "x"}, headers=h).json()["error"] == \
        "Only a need_help ticket can go back to todo."

    r = client.delete(f"/api/tickets/{first}", headers=h)
    assert r.status_code == 400 and r.json()["error"] == "Tick the box to delete the ticket."
    r = client.delete(f"/api/tickets/{first}?confirm=yes", headers=h)
    assert r.status_code == 200 and r.json()["notice"] == "Deleted A-1. Removed it from the dependencies of A-2."
    assert client.get(f"/api/tickets/{first}").status_code == 404

    assert client.delete(f"/api/projects/{pid}?confirm=yes", headers=h).status_code == 400  # it still has a ticket
    assert client.delete(f"/api/tickets/{second}?confirm=yes", headers=h).status_code == 200
    assert client.delete(f"/api/projects/{pid}", headers=h).json()["error"] == "Tick the box to delete the project."
    assert client.delete(f"/api/projects/{pid}?confirm=yes", headers=h).status_code == 200
    assert client.get("/api/projects").json()["projects"] == []


def test_epics_can_be_added_on_the_board_and_linked_from_tickets(client):
    h = sign_in(client)
    pid = make_project(client, h)
    bad = client.post(f"/api/projects/{pid}/epics", json={"name": ""}, headers=h)
    assert bad.status_code == 400 and "name" in bad.json()["error"].lower()
    epic = client.post(f"/api/projects/{pid}/epics", json={"name": "Checkout", "description": "Pay flow."}, headers=h)
    assert epic.status_code == 201
    eid = epic.json()["id"]
    assert eid == "E01" and epic.json()["notice"] == "Added E01."
    form = client.get(f"/api/projects/{pid}/ticket-form").json()
    assert form["options"]["epics"] == [{"id": "E01", "name": "Checkout", "description": "Pay flow."}]
    first = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Payment UI"}, headers=h).json()["key"]
    second = client.post(
        f"/api/projects/{pid}/tickets",
        json={"summary": "Tax line", "epic": eid, "depends_on": [first]},
        headers=h,
    )
    assert second.status_code == 201
    saved = client.get(f"/api/tickets/{second.json()['key']}").json()["input"]
    assert saved["epic"] == "E01" and saved["depends_on"] == [first]
    unknown = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Orphan", "epic": "E99"}, headers=h)
    assert unknown.status_code == 400 and "Unknown epic" in unknown.json()["error"]
    board = client.get(f"/api/projects/{pid}/board").json()
    assert board["epics"] == [{"id": "E01", "name": "Checkout", "description": "Pay flow.", "hue": 0, "done": 0, "total": 1}]


def test_a_github_project_needs_no_directory(client, env):
    h = sign_in(client)
    pid = make_project(client, h)
    assert client.get(f"/api/projects/{pid}/board").json()["directory_missing"] is True
    assert client.get(f"/api/projects/{pid}/requirements").json()["has_directory"] is False
    db = open_database()
    db.execute("UPDATE projects SET github_repo = 'acme/shop', directory = '/gone' WHERE id = :id", {"id": pid})
    db.close()
    board = client.get(f"/api/projects/{pid}/board").json()
    # No "set the directory" banner, and a stale legacy directory is not checked either.
    assert board["directory_missing"] is False and board["checkout_problems"] == []
    assert client.get(f"/api/projects/{pid}/requirements").json()["has_directory"] is True


def test_need_help_ticket_is_requeued_with_the_details_under_a_name(client, env):
    h = sign_in(client)
    pid = make_project(client, h)
    key = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Stuck"}, headers=h).json()["key"]
    db = open_database()
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Which DB?' WHERE ticket_key = :k", {"k": key})
    db.close()
    board = client.get(f"/api/projects/{pid}/board").json()
    need_help_col = next(c for c in board["columns"] if c["status"] == "need_help")
    assert need_help_col["tickets"][0]["help_note"] == "Which DB?"
    assert client.post(f"/api/tickets/{key}/requeue", json={"answer": "SQLite."}, headers=h).status_code == 200
    got = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert got["status"] == "todo" and got["help_note"] == "Which DB?\n\nDetails from u: SQLite."


def test_blocked_card_shows_where_it_was_blocked_from(client, env):
    h = sign_in(client)
    pid = make_project(client, h)
    key = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Stuck"}, headers=h).json()["key"]
    db = open_database()
    db.execute(
        "UPDATE tickets SET status = 'need_help', help_note = 'Which DB?', blocked_from = 'in_progress' WHERE ticket_key = :k",
        {"k": key},
    )
    db.close()
    board = client.get(f"/api/projects/{pid}/board").json()
    card = next(c for c in board["columns"] if c["status"] == "need_help")["tickets"][0]
    assert card["blocked_from"] == "in_progress" and card["blocked_from_label"] == "In progress"


def test_blocked_card_shows_a_short_note_but_the_log_page_keeps_the_full_one(client, env):
    h = sign_in(client)
    pid = make_project(client, h)
    key = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Stuck"}, headers=h).json()["key"]
    long = (
        "The job lease expired 2 times: no heartbeat from the agent for 5 minutes. "
        "It needs a person to look: open the ticket's Log.\n\n"
        "The agent's last output:\n" + ("x" * 5000)
    )
    db = open_database()
    db.execute("UPDATE tickets SET status = 'need_help', help_note = :n WHERE ticket_key = :k", {"n": long, "k": key})
    db.close()
    board = client.get(f"/api/projects/{pid}/board").json()
    need_help_col = next(c for c in board["columns"] if c["status"] == "need_help")
    shown = need_help_col["tickets"][0]["help_note"]
    assert len(shown) < 300 and "The agent's last output" not in shown
    assert client.get(f"/api/tickets/{key}/log").json()["ticket"]["help_note"] == long


def test_import_work_items_check_only_and_real(client):
    h = sign_in(client)
    pid = make_project(client, h)
    path = Path(__file__).resolve().parent / "fixtures" / "sample-work-items.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    with path.open("rb") as fh:
        r = client.post(f"/api/projects/{pid}/import?check=1", files={"work_items": (path.name, fh, "application/json")}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["checked"] is True
    assert r.json()["notice"] == f"OK: {len(doc['work_items'])} work items, {len(doc.get('epics', []))} epics. Nothing imported."
    assert client.get(f"/api/projects/{pid}/board").json()["total"] == 0

    r = client.post(f"/api/projects/{pid}/import", headers=h)
    assert r.status_code == 400 and r.json()["error"] == "Choose a work items JSON file."
    r = client.post(f"/api/projects/{pid}/import", files={"work_items": ("x.json", b"{nope", "application/json")}, headers=h)
    assert r.status_code == 400 and r.json()["error"].startswith("The work items file is not valid JSON")

    sample = json.dumps(sample_work_items()).encode()
    r = client.post(f"/api/projects/{pid}/import", files={"work_items": ("w.json", sample, "application/json")}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["notice"].startswith("Imported work items: 3 created")
    board = client.get(f"/api/projects/{pid}/board").json()
    assert board["total"] == 3
    assert {e["id"]: (e["done"], e["total"]) for e in board["epics"]} == {"E01": (0, 1), "E02": (0, 2)}
    filtered = client.get(f"/api/projects/{pid}/board?epic=E02").json()
    assert filtered["epic_filter"] == "E02"
    assert sorted(t["key"] for t in filtered["columns"][0]["tickets"]) == ["WI-002", "WI-003"]
    assert all(t["movable"] is False for t in filtered["columns"][0]["tickets"])
    assert client.get(f"/api/projects/{pid}/board?epic=E99").json()["epic_filter"] == ""


def test_requirement_add_edit_delete(client):
    pytest.importorskip("ticket_runner.services.drafts")  # delete checks the open drafts
    h = sign_in(client)
    pid = make_project(client, h)
    r = client.post(f"/api/projects/{pid}/requirements",
                    json={"kind": "non-functional", "area": "OPS", "priority": "must", "text": "Alert on outage."}, headers=h)
    assert r.status_code == 201 and r.json() == {"id": "NFR-OPS-01", "notice": "Added NFR-OPS-01."}
    r = client.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "id": "NFR-OPS-01", "text": "dup"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "NFR-OPS-01 is already a requirement."
    r = client.put(f"/api/projects/{pid}/requirements/nfr-ops-01", json={"kind": "constraint", "text": "Page on outage."}, headers=h)
    assert r.status_code == 200 and r.json()["notice"] == "Saved NFR-OPS-01."
    from ticket_runner.services.reqcatalog import requirement_catalogue

    db = open_database()
    assert requirement_catalogue(db, pid)["NFR-OPS-01"]["text"] == "Page on outage."
    assert requirement_catalogue(db, pid)["NFR-OPS-01"]["kind"] == "constraint"
    r = client.delete(f"/api/projects/{pid}/requirements/NFR-OPS-01", headers=h)
    assert r.status_code == 200 and r.json()["notice"] == "Deleted NFR-OPS-01."
    assert requirement_catalogue(db, pid) == {}
    db.close()
    r = client.delete(f"/api/projects/{pid}/requirements/NFR-OPS-01", headers=h)
    assert r.status_code == 400 and r.json()["error"] == "That requirement does not exist."


def test_attachment_upload_download_and_auth(client, env):
    h = sign_in(client)
    pid = make_project(client, h)
    key = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Files"}, headers=h).json()["key"]
    r = client.post(f"/api/tickets/{key}/files", headers=h,
                    files=[("files", ("shot.png", PNG, "image/png")), ("files", ("notes <1>.txt", b"hello", "text/plain"))])
    assert r.status_code == 201, r.text
    files = r.json()["files"]
    assert [f["filename"] for f in files] == ["shot.png", "notes <1>.txt"]
    image, text_file = files
    assert image["is_image"] is True and text_file["is_image"] is False
    assert (env / "root" / "data" / "attachments").is_dir()

    got = client.get(image["url"])
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["content-disposition"] == 'inline; filename="shot.png"'
    assert got.headers["cache-control"] == "private, no-store" and got.headers["x-content-type-options"] == "nosniff"
    got = client.get(text_file["url"])
    assert got.content == b"hello" and got.headers["content-type"] == "application/octet-stream"
    assert got.headers["content-disposition"] == 'attachment; filename="notes _1_.txt"'
    assert client.get("/api/files/9999").status_code == 404

    board_files = client.get(f"/api/projects/{pid}/board").json()["columns"][0]["tickets"][0]["files"]
    assert [f["id"] for f in board_files] == [image["id"], text_file["id"]]

    anonymous = TestClient(client.app)
    assert anonymous.get(image["url"]).status_code == 401
    assert client.delete(f"/api/files/{text_file['id']}").status_code == 403
    assert client.delete(f"/api/files/{text_file['id']}", headers=h).status_code == 200
    assert client.get(text_file["url"]).status_code == 404
    assert client.post(f"/api/tickets/{key}/files", headers=h, files=[("files", ("empty.txt", b"", "text/plain"))]).json()["error"] == \
        "The file is empty."


def test_map_data(client, env):
    pytest.importorskip("ticket_runner.services.map")
    h = sign_in(client)
    pid = make_project(client, h)
    doc = sample_work_items()
    doc["overview"] = {"summary": "Summary <b>escaped</b>.", "session_flow": [{"title": "Step one", "text": "Do it.", "refs": ["WI-001"]}]}
    r = client.post(f"/api/projects/{pid}/import", files={"work_items": ("w.json", json.dumps(doc).encode(), "application/json")}, headers=h)
    assert r.status_code == 200, r.text
    db = open_database()
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'WI-001'")
    db.close()
    data = client.get(f"/api/projects/{pid}/map").json()
    assert data["project"] == "Demo" and data["project_id"] == pid
    assert data["overview"]["summary"] == "Summary <b>escaped</b>."
    assert data["overview"]["session_flow"][0]["title"] == "Step one"
    items = {i["id"]: i for i in data["items"]}
    assert items["WI-001"]["st"] == "in_progress" and items["WI-001"]["nb"] == ["WI-002"]
    assert data["counts"]["in_progress"] == 1 and data["counts"]["todo"] == 2
    assert data["critical"] != [] and data["critical_days_label"] != ""
    assert any(g["term"] == "Masking / masked" for g in data["glossary"])
    assert data["phase_numbers"] == [0]
    assert TestClient(client.app).get(f"/api/projects/{pid}/map").status_code == 401

    # The board side of the PHP test: the in-progress card cannot be edited and can be stopped.
    board = client.get(f"/api/projects/{pid}/board").json()
    running = board["columns"][1]["tickets"]
    assert [t["key"] for t in running] == ["WI-001"] and running[0]["editable"] is False and running[0]["movable"] is False
    assert board["columns"][2]["label"] == "Ready for review"


def sample_draft_answer() -> dict:
    return {
        "summary": "TR-01 fits Scaffold; NFR-OPS-01 needs its own ticket.",
        "links": [{
            "ticket": "WI-001",
            "requirements": ["TR-01"],
            "criteria": [{"id": "AC-2", "covers": ["TR-01"]}],
            "reason": "The scaffold already lists every legacy action.",
        }],
        "tickets": [{
            "title": "Uptime alerting",
            "description": "Alert when the service is down.",
            "epic": "E01", "phase": 1, "priority": "should", "estimate_days": 2,
            "depends_on": ["WI-001"],
            "goal": "Someone hears within a minute.",
            "context": {"short_name": "Alerts", "why": "Outages go unseen.", "provides": "A pager hook.", "terms": []},
            "scope": {"in": ["Health check", "Pager"], "out": ["Dashboards"]},
            "deliverables": ["alerting.yml"],
            "decisions": ["Use the existing health route."],
            "done_looks_like": ["A stopped service pages."],
            "human_checks": [],
            "requirements": ["NFR-OPS-01"],
            "acceptance_criteria": [{"id": "AC-1", "criterion": "Given the service stops, a page is sent.",
                                     "verification": "integration", "threshold": "within 60 s", "covers": ["NFR-OPS-01"]}],
        }],
    }


def test_requirements_page_add_edit_queue_a_draft_and_accept_it_signed_in_only(client, env):
    drafts = pytest.importorskip("ticket_runner.services.drafts")
    repo = env / "repo"
    repo.mkdir()
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "directory": str(repo), "base_branch": "main", "key_prefix": "S"}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    sample = json.dumps(sample_with_requirements()).encode()
    assert client.post(f"/api/projects/{pid}/import", files={"work_items": ("w.json", sample, "application/json")}, headers=h).status_code == 200
    assert TestClient(client.app).get(f"/api/projects/{pid}/requirements").status_code == 401

    r = client.post(f"/api/projects/{pid}/requirements", headers=h,
                    json={"kind": "non-functional", "area": "OPS", "priority": "must", "text": "Alert <script>x</script> on outage."})
    assert r.json()["notice"] == "Added NFR-OPS-01."
    page = client.get(f"/api/projects/{pid}/requirements").json()
    rows = {row["id"]: row for row in page["rows"]}
    assert rows["NFR-OPS-01"]["requirement"]["text"] == "Alert <script>x</script> on outage."
    assert page["kinds"]["non-functional"] == "Non-functional"
    r = client.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "id": "FR-REG-04", "text": "dup"}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "FR-REG-04 is already a requirement."
    r = client.put(f"/api/projects/{pid}/requirements/NFR-OPS-01", json={"kind": "constraint", "text": "Page on outage."}, headers=h)
    assert r.json()["notice"] == "Saved NFR-OPS-01."

    r = client.post(f"/api/projects/{pid}/drafts", json={"ids": ["TR-01", "NFR-OPS-01"], "note": "One ticket please."}, headers=h)
    assert r.status_code == 201 and "is queued" in r.json()["notice"]
    draft_id = r.json()["id"]
    page = client.get(f"/api/projects/{pid}/requirements").json()
    assert page["drafts"][0]["note"] == "One ticket please." and page["drafts"][0]["status"] == "queued"
    assert page["stopped_with_open_drafts"] is True
    rows = {row["id"]: row for row in page["rows"]}
    assert rows["TR-01"]["in_draft"] is True and rows["NFR-OPS-01"]["can_delete"] is False

    answer = sample_draft_answer()
    plan = {"summary": "Plan <b>x</b>", "links": [{"ticket": "WI-001", "reason": "fits", "requirements": ["TR-01"], "criteria": []}],
            "tickets": [drafts.draft_ticket_input(answer["tickets"][0])]}
    db = open_database()
    db.execute("UPDATE drafts SET status = 'ready', result = :r", {"r": json.dumps({"answer": answer, "plan": plan})})
    page = client.get(f"/api/projects/{pid}/requirements").json()
    ready = page["drafts"][0]
    assert ready["status_label"] == "Ready for review" and ready["plan"]["summary"] == "Plan <b>x</b>" and ready["can_accept"]
    assert ready["plan"]["tickets"][0]["summary"] == "Uptime alerting"

    r = client.post(f"/api/projects/{pid}/drafts/{draft_id}/accept", headers=h)
    assert r.status_code == 200, r.text
    assert "accepted. Added S-" in r.json()["notice"]
    assert db.execute("SELECT COUNT(*) AS n FROM tickets WHERE ticket_key LIKE 'S-%'").fetchone()["n"] == 1
    db.close()
    r = client.delete(f"/api/projects/{pid}/requirements/TR-01", headers=h)
    assert r.status_code == 400 and "TR-01 is delivered by WI-001" in r.json()["error"]
    r = client.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "x"}, headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403 and r.json()["error"] == "The form expired. Try again."

    filtered = client.get(f"/api/projects/{pid}/requirements?state=none").json()
    assert all(row["state"] == "none" for row in filtered["rows"])


def test_spa_is_served_with_a_fallback_when_built(env, monkeypatch):
    dist = env / "root" / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    from ticket_runner.api.app import create_app

    c = TestClient(create_app())
    assert c.get("/").text.startswith("<!doctype html>")
    missing = c.get("/projects/3/board")
    assert missing.status_code == 404 and missing.text.startswith("<!doctype html>")
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert c.get("/../../secret").text.startswith("<!doctype html>")
    r = c.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"error": "Not found."}
    assert "default-src 'self'" in c.get("/").headers["content-security-policy"]


def test_runner_controls_stop_and_chat_use_the_runner(client, env):
    """Start/stop flip runner_on; the board says when no worker is running; stop and chat read the agent files."""
    from ticket_runner.services.runner import ticket_agent_file
    from ticket_runner.services.tickets import claim_next_ticket

    h = sign_in(client)
    pid = make_project(client, h)
    r = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Run me", "description": ""}, headers=h)
    assert r.status_code == 201, r.text
    key = r.json()["key"]

    started = client.post(f"/api/projects/{pid}/start", headers=h)
    assert started.status_code == 200 and started.json()["project"]["runner"] == "on", started.text
    board = client.get(f"/api/projects/{pid}/board").json()
    assert "The worker is not running" in board["runner_error"], board["runner_error"]
    assert client.get(f"/api/projects/{pid}/requirements").json()["runner_on"] is False

    db = open_database()
    claim_next_ticket(db, [pid])
    db.close()
    stopping = client.post(f"/api/projects/{pid}/stop", headers=h).json()["project"]
    assert stopping["runner"] == "stopping", "a project with a ticket in progress stopped at once"

    log = Path(ticket_agent_file(key, "log"))
    assert str(log).startswith(str(env)), "the agent log is outside the temp app root"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('{"type":"assistant","message":{"content":[{"type":"text","text":"Working on it."}]}}\n')
    card = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert card["has_log"] is True
    stopped = client.post(f"/api/tickets/{key}/stop", headers=h)
    assert stopped.status_code == 200, stopped.text
    log_view = client.get(f"/api/tickets/{key}/log").json()
    assert log_view["ticket"]["status"] == "todo" and log_view["runs"] == []
    assert log_view["entries"][0] == {"role": "agent", "text": "Working on it."}
    assert log_view["entries"][-1]["role"] == "note" and "Stopped from the board." in log_view["entries"][-1]["text"]
    assert client.get(f"/api/tickets/{key}/chat").status_code == 404
    again = client.post(f"/api/tickets/{key}/stop", headers=h)
    assert again.status_code == 400 and again.json()["error"] == "Only a ticket that is running can be stopped."

    # Nothing is in progress now: the board settles the stopping project to off.
    board = client.get(f"/api/projects/{pid}/board").json()
    assert board["project"]["runner"] == "off" and board["runner_error"] == ""
    assert client.post("/api/projects/999/stop", headers=h).status_code == 404


def test_human_approve_endpoint(client):
    """Owners can move a ticket from Human approval to In review (POST /human-approve)."""
    h = sign_in(client)
    pid = make_project(client, h, needs_design=False)
    key = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Gate", "human_approval": True}, headers=h).json()["key"]
    db = open_database()
    db.execute(
        "UPDATE tickets SET status = 'human_approval', pr_urls = 'https://github.com/acme/shop/pull/9' WHERE ticket_key = :key",
        {"key": key},
    )
    db.close()
    r = client.post(f"/api/tickets/{key}/human-approve", json={}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_review"
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["status"] == "in_review"
