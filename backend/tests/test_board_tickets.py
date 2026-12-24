"""Board overview without tickets, and paginated ticket lists with search."""

from __future__ import annotations

from ticket_runner.db import open_database

from _api_fixtures import client, env, make_project, sign_in  # noqa: F401


def _keys(payload: dict) -> list[str]:
    return [t["key"] for t in payload["tickets"]]


def test_board_overview_can_omit_tickets_and_keeps_column_counts(client):
    h = sign_in(client)
    pid = make_project(client, h)
    first = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Alpha card"}, headers=h).json()["key"]
    second = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Beta card"}, headers=h).json()["key"]

    full = client.get(f"/api/projects/{pid}/board").json()
    assert [t["key"] for t in full["columns"][0]["tickets"]] == [first, second]
    assert full["columns"][0]["count"] == 2

    overview = client.get(f"/api/projects/{pid}/board", params={"tickets": "0"}).json()
    assert overview["project"]["name"] == full["project"]["name"]
    assert overview["total"] == 2
    assert [c["status"] for c in overview["columns"]] == [c["status"] for c in full["columns"]]
    assert overview["columns"][0]["count"] == 2
    assert overview["columns"][0]["tickets"] == []
    assert all(c["tickets"] == [] for c in overview["columns"])
    assert overview["needs_you"] == []


def test_column_tickets_are_paginated_and_searchable(client):
    h = sign_in(client)
    pid = make_project(client, h)
    keys = []
    for i in range(5):
        keys.append(client.post(
            f"/api/projects/{pid}/tickets",
            json={"summary": f"Ticket {i}", "description": "plain" if i != 3 else "hidden needle"},
            headers=h,
        ).json()["key"])

    page = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "limit": 2, "offset": 0}).json()
    assert page["column"] == "todo" and page["count"] == 5 and page["limit"] == 2 and page["offset"] == 0
    assert page["has_more"] is True
    assert _keys(page) == keys[:2]
    assert page["tickets"][0]["position"] == 1 and page["tickets"][1]["position"] == 2

    rest = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "limit": 2, "offset": 2}).json()
    assert _keys(rest) == keys[2:4] and rest["has_more"] is True
    last = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "limit": 2, "offset": 4}).json()
    assert _keys(last) == keys[4:] and last["has_more"] is False

    by_name = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "q": "ticket 3"}).json()
    assert _keys(by_name) == [keys[3]] and by_name["count"] == 1
    by_desc = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "q": "NEEDLE"}).json()
    assert _keys(by_desc) == [keys[3]]
    by_key = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "q": keys[3]}).json()
    assert _keys(by_key) == [keys[3]]
    none = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "q": "no-such-ticket"}).json()
    assert none["tickets"] == [] and none["count"] == 0 and none["has_more"] is False

    empty_col = client.get(f"/api/projects/{pid}/tickets", params={"column": "done"}).json()
    assert empty_col["tickets"] == [] and empty_col["count"] == 0


def test_column_tickets_respect_epic_filter_and_reject_bad_input(client):
    h = sign_in(client)
    pid = make_project(client, h)
    epic = client.post(f"/api/projects/{pid}/epics", json={"name": "Checkout"}, headers=h).json()["id"]
    inside = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Pay", "epic": epic}, headers=h).json()["key"]
    client.post(f"/api/projects/{pid}/tickets", json={"summary": "Other"}, headers=h)

    filtered = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "epic": epic}).json()
    assert _keys(filtered) == [inside]
    overview = client.get(f"/api/projects/{pid}/board", params={"tickets": "0", "epic": epic}).json()
    assert overview["epic_filter"] == epic and overview["columns"][0]["count"] == 1

    bad_col = client.get(f"/api/projects/{pid}/tickets", params={"column": "nope"})
    assert bad_col.status_code == 400 and "column" in bad_col.json()["error"].lower()
    bad_limit = client.get(f"/api/projects/{pid}/tickets", params={"column": "todo", "limit": 0})
    assert bad_limit.status_code == 400
    missing_col = client.get(f"/api/projects/{pid}/tickets")
    assert missing_col.status_code == 400


def test_board_needs_you_lists_blocked_and_human_approval_without_loading_cards(client):
    h = sign_in(client)
    pid = make_project(client, h, needs_design=False)
    blocked = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Stuck"}, headers=h).json()["key"]
    gated = client.post(
        f"/api/projects/{pid}/tickets", json={"summary": "Gate", "human_approval": True}, headers=h,
    ).json()["key"]
    db = open_database()
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Which DB?' WHERE ticket_key = :k", {"k": blocked})
    db.execute("UPDATE tickets SET status = 'human_approval' WHERE ticket_key = :k", {"k": gated})
    db.close()

    overview = client.get(f"/api/projects/{pid}/board", params={"tickets": "0"}).json()
    kinds = {(row["kind"], row["key"]) for row in overview["needs_you"]}
    assert ("answer", blocked) in kinds
    assert ("approve", gated) in kinds
    assert all(c["tickets"] == [] for c in overview["columns"])


def test_column_tickets_require_membership(client):
    h = sign_in(client)
    pid = make_project(client, h)
    client.post(f"/api/projects/{pid}/tickets", json={"summary": "Mine"}, headers=h)
    assert client.get("/api/projects/99999/tickets", params={"column": "todo"}).status_code == 404
