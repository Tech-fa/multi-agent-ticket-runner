"""The jobs API (routers/jobs.py) with bearer tokens, as `trun` uses it. GitHub is a FakeGitHub."""

from __future__ import annotations

import pytest

from _api_fixtures import client, env, sign_in  # noqa: F401
from _github_fixtures import app_env, repo_routes  # noqa: F401
from _jobs_fixtures import REPO, check, member, pr_obj, pr_routes, ticket, user
from ticket_runner.db import open_database
from ticket_runner.services.tokens import create_token

PR = f"https://github.com/{REPO}/pull/5"


@pytest.fixture
def shop(client, app_env):
    """acme/shop with the App installed, started, two members with API tokens, one ticket."""
    app_env.routes.update(repo_routes(REPO, {"ticket-runner.yml": "test: npm test\n", "AGENTS.md": "# A\n",
                                            "docs/knowledge/README.md": "# Now\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    assert client.post(f"/api/projects/{pid}/start", headers=h).status_code == 200
    db = open_database()
    try:
        people = {}
        for login, gid in (("alice", 1), ("bob", 2), ("olga", 3), ("zed", 4)):
            u = user(db, login, gid)
            _, token = create_token(db, int(u["id"]), login + "-laptop")
            people[login] = {"id": int(u["id"]), "h": {"Authorization": "Bearer " + token}}
        member(db, pid, {"id": people["alice"]["id"]})
        member(db, pid, {"id": people["bob"]["id"]})
        member(db, pid, {"id": people["olga"]["id"]}, "owner")
        ticket(db, pid, "S-1")
    finally:
        db.close()
    return {"pid": pid, "admin": h, "fake": app_env, **people}


def test_next_heartbeat_log_and_chat(client, shop):
    a = shop["alice"]["h"]
    r = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude", "model": "opus"}, headers=a)
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["kind"] == "implement" and job["ticket"]["key"] == "S-1" and job["project"]["github_repo"] == REPO
    assert "trun report done" in job["brief"]
    run_id = job["run_id"]
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex"}, headers=shop["bob"]["h"]).status_code == 204
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex"}, headers=shop["zed"]["h"]).status_code == 403
    r = client.post(f"/api/jobs/{run_id}/heartbeat", json={"usage": {"input_tokens": 5, "output_tokens": 1}}, headers=a)
    assert r.status_code == 200 and r.json()["lease_expires_at"]
    assert client.post(f"/api/jobs/{run_id}/heartbeat", json={}, headers=shop["bob"]["h"]).status_code == 404
    r = client.post(f"/api/jobs/{run_id}/log", json={"lines": ['{"type":"assistant","message":{"content":"Working on it"}}']},
                    headers=a)
    assert r.status_code == 200, r.text
    log_view = client.get("/api/tickets/S-1/log", headers=a).json()
    assert {"role": "agent", "text": "Working on it"} in log_view["entries"]
    assert [(r["login"], r["machine"], r["kind"], r["ended_at"]) for r in log_view["runs"]] == [("alice", "mbp", "implement", "")]
    mine = client.get("/api/jobs/mine", headers=a).json()["runs"]
    assert [m["run_id"] for m in mine] == [run_id] and mine[0]["usage"]["input_tokens"] == 5
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=shop["admin"]).json()
    card = board["columns"][1]["tickets"][0]
    assert card["claim"]["login"] == "alice" and card["claim"]["machine"] == "mbp" and card["claim"]["model"] == "opus"
    assert card["usage_total"]["total_tokens"] == 6


def test_report_done_through_the_api_and_release(client, shop):
    a = shop["alice"]["h"]
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).json()
    shop["fake"].routes.update(pr_routes(pr_obj(body="## Testing\n\n`npm test`\n\n## Knowledge\n\nNo behaviour changed.\n"), files=[{"filename": "x.py", "status": "added"}],
                                         checks=[check("test", "success")]))
    r = client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "done", "pr_urls": [PR], "test_cmd": "npm test",
                                                               "test_output": "ok", "usage": {"output_tokens": 3}}, headers=a)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_review" and r.json()["ci_state"] == "passed"
    card = client.get("/api/tickets/S-1", headers=a).json()["ticket"]
    assert card["status"] == "in_review" and card["ci_state"] == "passed" and card["author"]["login"] == "alice"
    assert client.post(f"/api/jobs/{job['run_id']}/release", json={"reason": "x"}, headers=a).status_code == 409
    review = client.post("/api/jobs/next", json={"machine": "box", "agent": "codex"}, headers=shop["bob"]["h"]).json()
    assert review["kind"] == "review" and review["merge_method"] == "merge"
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=shop["admin"]).json()
    in_review_col = next(c for c in board["columns"] if c["status"] == "in_review")
    assert in_review_col["tickets"][0]["reviewer"]["login"] == "bob"
    ready = next(c for c in board["columns"] if c["status"] == "ready_for_review")
    assert ready["count"] == 0
    r = client.post(f"/api/jobs/{review['run_id']}/release", json={"reason": "no time"}, headers=shop["bob"]["h"])
    assert r.status_code == 200
    assert client.get("/api/tickets/S-1", headers=a).json()["ticket"]["reviewer"] is None


def test_report_done_problems_are_400(client, shop):
    a = shop["alice"]["h"]
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).json()
    shop["fake"].routes.update(pr_routes(pr_obj(ref="other")))
    r = client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "done", "pr": PR, "test_cmd": "npm test"}, headers=a)
    assert r.status_code == 400 and "branch must be S-1" in r.json()["error"]
    assert client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "nope"}, headers=a).status_code == 400
    r = client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "need_help", "note": "Stuck."}, headers=a)
    assert r.status_code == 200
    assert client.get("/api/tickets/S-1", headers=a).json()["ticket"]["status"] == "todo"  # the next agent tries


def test_assignee(client, shop):
    o, m = shop["olga"]["h"], shop["alice"]["h"]
    r = client.put("/api/tickets/S-1/assignee", json={"user_id": shop["bob"]["id"]}, headers=o)
    assert r.status_code == 200 and r.json()["assignee"]["login"] == "bob"
    assert client.put("/api/tickets/S-1/assignee", json={"user_id": shop["bob"]["id"]}, headers=m).status_code == 403
    assert client.put("/api/tickets/S-1/assignee", json={"user_id": shop["zed"]["id"]}, headers=o).status_code == 400
    assert client.get("/api/tickets/S-1", headers=o).json()["ticket"]["assignee"]["login"] == "bob"
    assert client.post("/api/jobs/next", json={"machine": "m", "agent": "claude"}, headers=m).status_code == 204
    assert client.put("/api/tickets/S-1/assignee", json={"user_id": None}, headers=o).json()["assignee"] is None


def test_github_token_through_the_api(client, shop, caplog):
    import json
    import logging

    from _github_fixtures import JOB_TOKEN, READ_PERMISSIONS, TOKEN
    from ticket_runner.services.github_app import JOB_TOKEN_PERMISSIONS

    caplog.set_level(logging.DEBUG)
    a, b = shop["alice"]["h"], shop["bob"]["h"]
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).json()
    run_id = job["run_id"]
    r = client.post(f"/api/jobs/{run_id}/github-token", headers=a)
    assert r.status_code == 200, r.text
    assert r.json()["token"] == JOB_TOKEN and r.json()["expires_at"]
    assert TOKEN not in r.text
    posts = [req for req in shop["fake"].requests if req.method == "POST" and req.url.path.endswith("/access_tokens")
             and req.content]
    body = json.loads(posts[-1].content)
    assert body["repositories"] == ["shop"] and body["permissions"] == JOB_TOKEN_PERMISSIONS
    assert JOB_TOKEN not in caplog.text
    assert client.post(f"/api/jobs/{run_id}/github-token", headers=b).status_code == 404
    again = client.post(f"/api/jobs/{run_id}/github-token", headers=a)
    assert again.status_code == 429
    client.post(f"/api/jobs/{run_id}/release", json={"reason": "x"}, headers=a)
    assert client.post(f"/api/jobs/{run_id}/github-token", headers=a).status_code == 409
    shop["fake"].installation_permissions = dict(READ_PERMISSIONS)
    job2 = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).json()
    refused = client.post(f"/api/jobs/{job2['run_id']}/github-token", headers=a)
    assert refused.status_code == 409 and refused.json()["reason"] == "app_read_only"
    assert JOB_TOKEN not in refused.text


def test_cookie_requests_need_csrf(client, shop):
    assert client.post("/api/jobs/next", json={"machine": "m", "agent": "claude"}, headers={}).status_code in (401, 403)


def test_a_blocked_ticket_is_answered_by_an_owner_or_whose_agent_ran_it(client, shop, monkeypatch):
    monkeypatch.setenv("AGENT_HELP_ATTEMPTS", "1")
    a, b = shop["alice"]["h"], shop["bob"]["h"]
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).json()
    r = client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "need_help", "note": "Which DB?"}, headers=a)
    assert r.status_code == 200, r.text
    def need_help_card(board):
        return next(c for c in board["columns"] if c["status"] == "need_help")["tickets"][0]

    card = need_help_card(client.get(f"/api/projects/{shop['pid']}/board", headers=b).json())
    assert card["key"] == "S-1" and card["blocked_for"]["login"] == "alice" and card["can_answer"] is False
    assert card["has_log"] is True
    r = client.post("/api/tickets/S-1/requeue", json={"answer": "Postgres."}, headers=b)
    assert r.status_code == 403 and r.json()["error"] == "Only a project owner or alice, whose agent ran it, can answer it."
    mine = need_help_card(client.get(f"/api/projects/{shop['pid']}/board", headers=a).json())
    assert mine["can_answer"] is True
    r = client.post("/api/tickets/S-1/requeue", json={"answer": "Postgres."}, headers=a)
    assert r.status_code == 200, r.text
    log_view = client.get("/api/tickets/S-1/log", headers=b).json()
    assert log_view["ticket"]["status"] == "todo"
    assert log_view["ticket"]["help_note"].endswith("\n\nDetails from alice: Postgres.")
    assert log_view["runs"][0]["outcome"] == "need_help" and log_view["runs"][0]["note"] == "Which DB?"
    # An owner's token in a shared project proposes the answer; an owner approves it in the browser.
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=b).json()
    client.post(f"/api/jobs/{job['run_id']}/report", json={"kind": "need_help", "note": "Which version?"}, headers=b)
    proposed = client.post("/api/tickets/S-1/requeue", json={"answer": "16."}, headers=shop["olga"]["h"])
    assert proposed.status_code == 202, proposed.text
    proposal_id = proposed.json()["proposal"]["id"]
    approved = client.post(f"/api/proposals/{proposal_id}/approve", json={}, headers=shop["admin"])
    assert approved.status_code == 200, approved.text
    assert client.get("/api/tickets/S-1", headers=b).json()["ticket"]["status"] == "todo"


def test_the_board_counts_connected_agents_and_says_why_a_review_waits(client, shop):
    a, b = shop["alice"]["h"], shop["bob"]["h"]
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()
    assert board["agents"] == {"connected": 0, "active": 0, "idle": 0, "limited": 0, "waiting": 0, "agents": []}
    assert client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a).status_code == 200
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex"}, headers=b).status_code == 204
    # A one-off `trun next` is no connected loop.
    client.post("/api/jobs/next", json={"machine": "tab", "agent": "cursor", "interactive": True}, headers=shop["olga"]["h"])
    agents = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()["agents"]
    assert (agents["connected"], agents["active"], agents["idle"], agents["limited"]) == (2, 1, 1, 0)
    by = {x["login"]: x for x in agents["agents"]}
    assert by["alice"]["state"] == "active" and by["alice"]["jobs"] == [{"kind": "implement", "key": "S-1"}]
    assert by["bob"]["state"] == "idle" and by["bob"]["machine"] == "box"

    until = "2026-12-16T15:00:00+01:00"
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex", "kinds": ["merge"],
                                               "usage_limit_until": until}, headers=b).status_code == 204
    waiting = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()["agents"]
    bob = next(x for x in waiting["agents"] if x["login"] == "bob")
    assert bob["state"] == "usage_limit" and bob["limit_until"] == until
    assert waiting["waiting"] == 1

    db = open_database()
    try:
        db.execute("UPDATE tickets SET status = 'in_review', ci_state = 'pending', claim_user_id = NULL, claim_run_id = '', "
                   "author_user_id = :u WHERE ticket_key = 'S-1'", {"u": shop["alice"]["id"]})
    finally:
        db.close()
    card = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()["columns"][2]["tickets"][0]
    assert card["review_wait"] == "Waiting for CI before a review."


def _board_card(client, shop, headers, key="S-1"):
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=headers).json()
    for column in board["columns"]:
        for card in column["tickets"]:
            if card["key"] == key:
                return card
    raise AssertionError(key + " is not on the board")


def test_review_wait_says_when_no_connected_agent_can_do_the_test(client, shop):
    a, b = shop["alice"]["h"], shop["bob"]["h"]
    db = open_database()
    try:
        db.execute("UPDATE tickets SET status = 'in_review', ci_state = 'passed', claim_user_id = NULL, claim_run_id = '', "
                   "reviewer_user_id = NULL, author_user_id = :u, test_needs = 'browser' WHERE ticket_key = 'S-1'",
                   {"u": shop["alice"]["id"]})
    finally:
        db.close()
    # Older trun sends no can: able to do none. Only the author is connected, and cannot use a browser.
    assert client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude", "kinds": ["implement"]},
                       headers=a).status_code == 204
    wait = _board_card(client, shop, a)["review_wait"]
    assert wait.startswith("Waiting for a reviewer that can use a browser. No connected agent can.")
    assert "only alice" not in wait
    assert client.get("/api/tickets/S-1", headers=a).json()["ticket"]["review_wait"] == wait

    # The same author can do the test: the old message still shows.
    assert client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude", "kinds": ["implement"],
                                               "can": ["browser"]}, headers=a).status_code == 204
    wait = _board_card(client, shop, a)["review_wait"]
    assert wait == "Waiting for a reviewer: only alice's agent is connected, so it reviews its own pull request next."
    assert client.get("/api/tickets/S-1", headers=a).json()["ticket"]["review_wait"] == wait

    # Another member is connected but cannot use a browser either, and the author cannot either.
    assert client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude", "kinds": ["implement"]},
                       headers=a).status_code == 204
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex", "kinds": ["implement"]},
                       headers=b).status_code == 204
    wait = _board_card(client, shop, a)["review_wait"]
    assert wait.startswith("Waiting for a reviewer that can use a browser. No connected agent can.")

    # Bob can: a free agent takes it.
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex", "kinds": ["implement"],
                                               "can": ["browser"]}, headers=b).status_code == 204
    wait = _board_card(client, shop, a)["review_wait"]
    assert wait == "Waiting for a reviewer: the next free agent takes it."


def test_an_open_run_can_report_on_the_previous_cli_but_cannot_take_a_new_job(client, shop):
    """After the server starts expecting a newer trun, a run that is already open still reports."""
    import os
    from pathlib import Path

    a = {**shop["alice"]["h"], "User-Agent": "trun/0.1.0"}
    job = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"},
                      headers=shop["alice"]["h"]).json()
    folder = Path(os.environ["TICKET_RUNNER_ROOT"]) / "cli-dist"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "trun-0.2.0-py3-none-any.whl").write_bytes(b"wheel 0.2.0")
    refused = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a)
    assert refused.status_code == 426
    beat = client.post(f"/api/jobs/{job['run_id']}/heartbeat", json={}, headers=a)
    assert beat.status_code == 200, beat.text
    log = client.post(f"/api/jobs/{job['run_id']}/log", json={"lines": ["still uploading"]}, headers=a)
    assert log.status_code == 200, log.text
    shop["fake"].routes.update(pr_routes(pr_obj(body="## Testing\n\n`npm test`\n\n## Knowledge\n\nNo behaviour changed.\n"),
                                         files=[{"filename": "x.py", "status": "added"}],
                                         checks=[check("test", "success")]))
    reported = client.post(f"/api/jobs/{job['run_id']}/report",
                           json={"kind": "done", "pr_urls": [PR], "test_cmd": "npm test"}, headers=a)
    assert reported.status_code == 200, reported.text


def test_custom_agent_name_is_stored_and_shown(client, shop):
    """Custom agent names are accepted and treated as untrusted text."""
    a = shop["alice"]["h"]
    r = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "my-agent"}, headers=a)
    assert r.status_code == 200, r.text
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()
    assert any(item["agent"] == "my-agent" for item in board["agents"]["agents"])
    runs = client.get("/api/tickets/S-1/runs", headers=a).json()["runs"]
    assert any(row["agent"] == "my-agent" for row in runs)
    # Presence still records a custom name when no job is free. HTML is stored as text.
    idle = client.post("/api/jobs/next", json={"machine": "box", "agent": "<b>x</b>"}, headers=shop["bob"]["h"])
    assert idle.status_code == 204, idle.text
    board = client.get(f"/api/projects/{shop['pid']}/board", headers=a).json()
    assert any(item["agent"] == "<b>x</b>" for item in board["agents"]["agents"])
