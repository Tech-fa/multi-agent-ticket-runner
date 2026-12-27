"""Which agents are connected, and what they are doing.

A `trun work` loop asks POST /api/jobs/next at least every 5 minutes when it has nothing to do (its back-off tops
out at 300 s) and sends a heartbeat every minute for each job it runs. Each of those calls marks its
(user, machine, agent) as seen here, with the project it asked for (0: every project of the user) and whether its
owner's token budget was reached. An agent seen in the last CONNECTED_SECONDS is connected. `trun next` (one job,
by hand) is no loop, so it is not counted.

For one project an agent is:
- active: it holds an open job (implement, review, merge or draft) in the project;
- limited: connected but over its owner's token budget, so it takes only merge jobs;
- usage_limit: connected but waiting for the agent's own usage limit to reset;
- idle: connected, waiting for work.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..db import Connection, fetch_all

CONNECTED_SECONDS = 7 * 60  # the longest idle wait (300 s) plus room for a slow round trip
READY, BUDGET, USAGE_LIMIT = "ready", "budget", "usage_limit"


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _can_text(can: list[str] | None) -> str:
    from .tickets import TEST_NEEDS

    if not isinstance(can, (list, tuple)):
        return ""
    wanted = {str(c).strip().lower() for c in can}
    return ",".join(n for n in TEST_NEEDS if n in wanted)


def seen(db: Connection, user_id: int, machine: str, agent: str, now: datetime, *,
         project_id: int | None = None, state: str | None = None, can: list[str] | None = None,
         limit_until: str | None = None) -> None:
    """Mark the agent as seen now. project_id, state and can are kept as they were when not given (a heartbeat).
    An older trun that sends no `can` is stored as able to do none, as when jobs are handed out."""
    until = (limit_until or "")[:40] if state is not None else ""
    params = {"u": int(user_id), "m": machine, "a": agent, "p": int(project_id or 0), "s": state or READY,
              "c": _can_text(can) if can is not None or state is not None else "",
              "l": until, "now": _stamp(now)}
    if state is None:  # a heartbeat: only the time changes
        update = "last_seen = excluded.last_seen"
    else:
        update = ("last_seen = excluded.last_seen, project_id = excluded.project_id, state = excluded.state, "
                  "can = excluded.can, limit_until = excluded.limit_until")
    db.execute(f"""INSERT INTO agent_presence (user_id, machine, agent, project_id, state, can, limit_until, last_seen)
                   VALUES (:u, :m, :a, :p, :s, :c, :l, :now)
                   ON CONFLICT (user_id, machine, agent) DO UPDATE SET {update}""", params)


def _serves(db: Connection, row: dict, project_id: int, roles: dict[int, str | None]) -> bool:
    from .members import project_role
    from .users import user_by_id

    if int(row["project_id"] or 0) not in (0, project_id):
        return False
    uid = int(row["user_id"])
    if uid not in roles:
        user = user_by_id(db, uid)
        roles[uid] = project_role(db, user, project_id) if user else None
    return roles[uid] is not None


def project_agents(db: Connection, project_id: int, now: datetime | None = None) -> dict:
    """{connected, active, idle, limited, waiting, agents: [{user_id, login, machine, agent, state, limit_until, jobs}]}
    for the project: the connected agents that work on it, and any agent holding one of its jobs."""
    now = (now or datetime.now(timezone.utc))
    fresh = _stamp(now - timedelta(seconds=CONNECTED_SECONDS))
    rows = fetch_all(db, """SELECT p.*, u.login FROM agent_presence p JOIN users u ON u.id = p.user_id
                            WHERE p.last_seen >= :fresh ORDER BY u.login, p.machine, p.agent""", {"fresh": fresh})
    runs = fetch_all(db, """SELECT r.user_id, r.machine, r.agent, r.kind, r.ticket_key, r.draft_id, u.login
                            FROM job_runs r JOIN users u ON u.id = r.user_id
                            WHERE r.project_id = :p AND r.ended_at = '' AND r.lease_expires_at >= :now
                            ORDER BY r.started_at""", {"p": project_id, "now": _stamp(now)})
    agents: dict[tuple, dict] = {}
    roles: dict[int, str | None] = {}
    for row in rows:
        if _serves(db, row, project_id, roles):
            if row["state"] == USAGE_LIMIT:
                shown = "usage_limit"
            elif row["state"] == BUDGET:
                shown = "limited"
            else:
                shown = "idle"
            agents[(int(row["user_id"]), row["machine"], row["agent"])] = {
                "user_id": int(row["user_id"]), "login": str(row["login"]), "machine": str(row["machine"]),
                "agent": str(row["agent"]), "state": shown, "jobs": [],
                "limit_until": str(row.get("limit_until") or "") if shown == "usage_limit" else "",
                "last_seen": str(row["last_seen"]),
                "can": [n for n in str(row.get("can") or "").split(",") if n]}
    for r in runs:
        key = (int(r["user_id"]), r["machine"], r["agent"])
        entry = agents.setdefault(key, {"user_id": key[0], "login": str(r["login"]), "machine": str(r["machine"]),
                                        "agent": str(r["agent"]), "state": "idle", "jobs": [], "limit_until": "",
                                        "last_seen": "", "can": []})
        entry["state"] = "active"
        entry["jobs"].append({"kind": str(r["kind"]),
                              "key": str(r["ticket_key"] or "") or ("draft " + str(r["draft_id"] or ""))})
    listed = list(agents.values())
    count = {s: sum(1 for a in listed if a["state"] == s) for s in ("active", "idle", "limited")}
    count["waiting"] = sum(1 for a in listed if a["state"] == "usage_limit")
    return {"connected": len(listed), **count, "agents": listed}


def user_agents(db: Connection, user_id: int, now: datetime | None = None) -> dict:
    """{connected, agents: [{machine, agent, last_seen, project_id}]} for this person's `trun work` loops.

    `trun next` is no loop, so it is not counted. An agent seen in the last CONNECTED_SECONDS is connected."""
    now = (now or datetime.now(timezone.utc))
    fresh = _stamp(now - timedelta(seconds=CONNECTED_SECONDS))
    rows = fetch_all(db, """SELECT machine, agent, last_seen, project_id FROM agent_presence
                            WHERE user_id = :u AND last_seen >= :fresh ORDER BY machine, agent""",
                     {"u": int(user_id), "fresh": fresh})
    agents = [{"machine": str(row["machine"]), "agent": str(row["agent"]), "last_seen": str(row["last_seen"]),
               "project_id": int(row["project_id"] or 0)} for row in rows]
    return {"connected": len(agents) > 0, "agents": agents}


def other_reviewer_connected(db: Connection, project_id: int, user_id: int, now: datetime) -> bool:
    """Is an agent of another member connected to the project and able to take a review (not over budget)?
    When none is, the author's own agent reviews its pull request."""
    info = project_agents(db, project_id, now)
    return any(a["user_id"] != int(user_id) and a["state"] not in ("limited", "usage_limit") for a in info["agents"])
