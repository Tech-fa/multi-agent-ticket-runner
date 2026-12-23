"""GET /api/agents/me: the signed-in person's own `trun work` loops, for the Connect your agent page."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from _api_fixtures import client, env, sign_in  # noqa: F401
from ticket_runner.db import open_database
from ticket_runner.services.presence import CONNECTED_SECONDS, seen


def test_agents_me_needs_a_login(client):  # noqa: F811
    r = client.get("/api/agents/me")
    assert r.status_code == 401


def test_agents_me_is_connected_after_trun_work_is_seen(client):  # noqa: F811
    h = sign_in(client)
    empty = client.get("/api/agents/me", headers=h)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"connected": False, "agents": []}

    uid = client.get("/api/session").json()["user"]["id"]
    now = datetime.now(timezone.utc)
    db = open_database()
    try:
        seen(db, uid, "laptop", "claude", now, project_id=0)
        seen(db, uid, "old", "codex", now - timedelta(seconds=CONNECTED_SECONDS + 30), project_id=0)
    finally:
        db.close()

    body = client.get("/api/agents/me", headers=h).json()
    assert body["connected"] is True
    assert [(a["machine"], a["agent"]) for a in body["agents"]] == [("laptop", "claude")]
