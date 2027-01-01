"""Token usage: the numbers behind the /usage dashboard and a card's run history (phase 2, step 6).

Every job is one job_runs row with the token counts `trun` measured (or the agent self-reported). This module
only reads them. Visibility is decided here, not in the page:

- the admin sees every row;
- an owner sees every row of the projects they own;
- a member sees only their own rows, plus their project's totals (one number per project, no per-user split).

Dates are UTC days (YYYY-MM-DD) on started_at; `to` is inclusive.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from ..db import Connection, fetch_all
from ..coerce import to_int
from .users import is_admin

GROUPS = ("user", "project", "ticket", "kind", "agent", "model", "day")
KINDS = ("implement", "review", "draft", "merge")
SOURCES = ("measured", "self_reported", "unavailable")
DEFAULT_DAYS = 30
MAX_DAYS = 400
TOP_TICKETS = 10

# Runs whose tokens are known, and runs whose tokens are not. A merge runs no agent, so without usage it really used
# 0 and is in neither count.
_COVERAGE = """COUNT(*) FILTER (WHERE r.usage_source IN ('measured', 'self_reported')) AS measured_runs,
               COUNT(*) FILTER (WHERE r.usage_source NOT IN ('measured', 'self_reported')
                                  AND r.kind <> 'merge') AS unmeasured_runs"""
_SUMS = f"""COUNT(*) AS runs, {_COVERAGE}, COALESCE(SUM(r.input_tokens), 0) AS input, COALESCE(SUM(r.output_tokens), 0) AS output,
            COALESCE(SUM(r.cache_read_tokens), 0) AS cache_read, COALESCE(SUM(r.cache_write_tokens), 0) AS cache_write,
            SUM(r.cost_usd) AS cost_usd, COUNT(r.cost_usd) AS cost_known_runs"""


class UsageForbidden(PermissionError):
    """The viewer asked for rows they may not see (403)."""


class UsageNotFound(LookupError):
    """A project the viewer is not in (404, as for one that does not exist)."""


# --- the request -----------------------------------------------------------------------------------------------

def _day(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"{name} must be a day like 2026-12-01.") from None


def period(from_: str = "", to: str = "", today: date | None = None) -> tuple[date, date]:
    """(first day, last day), both inclusive. Missing ends: the last DEFAULT_DAYS days up to today (UTC)."""
    today = today or datetime.now(timezone.utc).date()
    end = _day(to, "to") if (to or "").strip() else today
    start = _day(from_, "from") if (from_ or "").strip() else end - timedelta(days=DEFAULT_DAYS - 1)
    if start > end:
        raise ValueError("from must be on or before to.")
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError(f"Pick a period of at most {MAX_DAYS} days.")
    return start, end


def _bounds(start: date, end: date) -> tuple[str, str]:
    """started_at is stored as 2026-12-16T10:00:00+00:00, so UTC days compare as text."""
    return start.isoformat() + "T00:00:00", (end + timedelta(days=1)).isoformat() + "T00:00:00"


# --- who sees what ---------------------------------------------------------------------------------------------

def _memberships(db: Connection, user: dict) -> dict[int, str]:
    """{project_id: 'owner'|'member'} of the user's approved memberships."""
    rows = fetch_all(db, "SELECT project_id, role FROM project_members WHERE user_id = :u AND status = 'approved'",
                     {"u": int(user["id"])})
    return {int(r["project_id"]): ("owner" if r["role"] == "owner" else "member") for r in rows}


def scope(db: Connection, user: dict, project_id: int = 0, user_id: int = 0) -> dict:
    """What the viewer may see for this request:
    {kind: all|owner|member, where: SQL on job_runs r, params, member_projects: [ids whose totals only they see]}.
    A project the viewer is not in is UsageNotFound; another user's rows a member asks for are UsageForbidden."""
    me = int(user["id"])
    if is_admin(user):
        where, params = ["1 = 1"], {}
        if project_id:
            where.append("r.project_id = :pid")
            params["pid"] = project_id
        if user_id:
            where.append("r.user_id = :uid")
            params["uid"] = user_id
        return {"kind": "all", "where": " AND ".join(where), "params": params, "member_projects": []}
    roles = _memberships(db, user)
    if project_id and project_id not in roles:
        raise UsageNotFound("That project does not exist.")
    projects = [project_id] if project_id else sorted(roles)
    owned = [p for p in projects if roles.get(p) == "owner"]
    member_of = [p for p in projects if roles.get(p) == "member"]
    if user_id and user_id != me and not owned:
        raise UsageForbidden("You can only see your own usage. A project owner sees everyone's.")
    params: dict[str, Any] = {"me": me}
    owned_in = ", ".join(f":o{i}" for i in range(len(owned)))
    params.update({f"o{i}": p for i, p in enumerate(owned)})
    parts = [f"r.project_id IN ({owned_in})"] if owned else []
    # Their own rows everywhere they are a member (and, with no project filter, anywhere they worked before
    # that is not hidden from them now).
    if project_id:
        if member_of:
            parts.append("(r.project_id = :pid AND r.user_id = :me)")
            params["pid"] = project_id
    else:
        from .members import hidden_from

        unseen = hidden_from(db, user)
        params.update({f"h{i}": p for i, p in enumerate(unseen)})
        parts.append("(r.user_id = :me" + (" AND r.project_id NOT IN (" + ", ".join(f":h{i}" for i in range(len(unseen)))
                                           + ")" if unseen else "") + ")")
    where = "(" + " OR ".join(parts) + ")" if parts else "0 = 1"
    if user_id:
        where += " AND r.user_id = :uid"
        params["uid"] = user_id
    return {"kind": "owner" if owned else "member", "where": where, "params": params, "member_projects": member_of}


# --- numbers ---------------------------------------------------------------------------------------------------

def _coverage(row: dict) -> dict:
    return {k: to_int(row.get(k) or 0) for k in ("measured_runs", "unmeasured_runs")}


def _num(row: dict) -> dict:
    tokens = {k: to_int(row.get(k) or 0) for k in ("input", "output", "cache_read", "cache_write")}
    cost = row.get("cost_usd")
    return {"runs": to_int(row.get("runs") or 0), **_coverage(row), **tokens, "total": sum(tokens.values()),
            "cost_usd": None if cost is None else round(float(cost), 4)}


def _filters(scope_: dict, start: date, end: date, kind: str) -> tuple[str, dict]:
    lo, hi = _bounds(start, end)
    where = scope_["where"] + " AND r.started_at >= :lo AND r.started_at < :hi"
    params = {**scope_["params"], "lo": lo, "hi": hi}
    if kind:
        where += " AND r.kind = :kind"
        params["kind"] = kind
    return where, params


def _totals(db: Connection, where: str, params: dict) -> dict:
    row = fetch_all(db, f"SELECT {_SUMS} FROM job_runs r WHERE {where}", params)[0]
    out = _num(row)
    out["cost_known_runs"] = to_int(row.get("cost_known_runs") or 0)
    by_source = {s: 0 for s in SOURCES}
    for r in fetch_all(db, f"SELECT r.usage_source AS s, COUNT(*) AS n FROM job_runs r WHERE {where} GROUP BY r.usage_source",
                       params):
        name = str(r["s"] or "unavailable")
        by_source[name if name in by_source else "unavailable"] += to_int(r["n"])
    out["by_source"] = by_source
    return out


# group: (key expression, join, label expression)
_GROUP_SQL = {
    "user": ("r.user_id", "LEFT JOIN users u ON u.id = r.user_id", "u.login"),
    "project": ("r.project_id", "LEFT JOIN projects p ON p.id = r.project_id", "p.name"),
    "ticket": ("r.ticket_key", "LEFT JOIN tickets t ON t.ticket_key = r.ticket_key", "t.summary"),
    "kind": ("r.kind", "", "r.kind"),
    "agent": ("r.agent", "", "r.agent"),
    "model": ("r.model", "", "r.model"),
    "day": ("substr(r.started_at, 1, 10)", "", "substr(r.started_at, 1, 10)"),
}


def _groups(db: Connection, group: str, where: str, params: dict, start: date, end: date) -> list[dict]:
    key_sql, join, label_sql = _GROUP_SQL[group]
    extra = " AND r.ticket_key <> ''" if group == "ticket" else ""
    avatar = ", MAX(u.avatar_url) AS avatar_url" if group == "user" else ""
    rows = fetch_all(db, f"""SELECT {key_sql} AS gkey, MAX({label_sql}) AS label{avatar}, {_SUMS}
                             FROM job_runs r {join} WHERE {where}{extra} GROUP BY gkey""", params)
    out = []
    for r in rows:
        key = r["gkey"]
        item: dict[str, Any] = {"key": key if group in ("user", "project") else str(key or "")}
        label = str(r.get("label") or "")
        item["label"] = label or (str(key) if key not in (None, "") else "(unknown)")
        if group == "user":
            item["avatar_url"] = str(r.get("avatar_url") or "")
        item.update(_num(r))
        out.append(item)
    if group == "day":
        seen = {g["key"]: g for g in out}
        out = []
        day = start
        while day <= end:
            k = day.isoformat()
            out.append(seen.get(k) or {"key": k, "label": k, **_num({})})
            day += timedelta(days=1)
        return out
    out.sort(key=lambda g: (-g["total"], -g["runs"], str(g["label"]).lower()))
    return out


def _merged(db: Connection, where: str, params: dict) -> tuple[int, int | None]:
    """(merged tickets, tokens per merged ticket) among the rows in view: tickets that are done now, and the
    tokens of their runs in view (every kind: implement, review, merge). None when none of those runs was measured."""
    row = fetch_all(db, f"""SELECT COUNT(DISTINCT r.ticket_key) AS n, {_COVERAGE},
                               COALESCE(SUM(r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_write_tokens), 0) AS total
                             FROM job_runs r JOIN tickets t ON t.ticket_key = r.ticket_key
                             WHERE {where} AND r.ticket_key <> '' AND t.status = 'done'""", params)[0]
    n = to_int(row.get("n") or 0)
    return n, (round(to_int(row.get("total") or 0) / n) if n and to_int(row["measured_runs"]) else None)


def _top_tickets(db: Connection, where: str, params: dict) -> list[dict]:
    rows = fetch_all(db, f"""SELECT r.ticket_key AS key, MAX(t.summary) AS summary, MAX(r.project_id) AS project_id,
                               COUNT(*) AS runs, {_COVERAGE},
                               SUM(r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_write_tokens) AS total
                             FROM job_runs r LEFT JOIN tickets t ON t.ticket_key = r.ticket_key
                             WHERE {where} AND r.ticket_key <> '' GROUP BY r.ticket_key
                             ORDER BY total DESC, runs DESC, r.ticket_key LIMIT {TOP_TICKETS}""", params)
    return [{"key": str(r["key"]), "summary": str(r.get("summary") or ""), "project_id": to_int(r.get("project_id") or 0),
             "total": to_int(r.get("total") or 0), "runs": to_int(r["runs"]), **_coverage(r)} for r in rows]


def _project_totals(db: Connection, project_ids: list[int], start: date, end: date, kind: str) -> list[dict]:
    """Everyone's totals of the projects where the viewer is a plain member: one row per project."""
    out = []
    for pid in project_ids:
        where, params = _filters({"where": "r.project_id = :pid", "params": {"pid": pid}}, start, end, kind)
        name = fetch_all(db, "SELECT name FROM projects WHERE id = :id", {"id": pid})
        out.append({"project_id": pid, "project_name": str(name[0]["name"]) if name else "",
                    **_totals(db, where, params)})
    return out


def _filter_options(db: Connection, user: dict, scope_: dict) -> dict:
    """The projects the viewer can pick, and (owner, admin) the people."""
    if is_admin(user):
        projects = fetch_all(db, "SELECT id, name FROM projects ORDER BY lower(name), id")
        people = fetch_all(db, """SELECT DISTINCT u.id, u.login, u.avatar_url FROM users u
                                  JOIN job_runs r ON r.user_id = u.id ORDER BY u.login""")
        roles = {int(p["id"]): "admin" for p in projects}
    else:
        roles = _memberships(db, user)
        projects = [p for p in fetch_all(db, "SELECT id, name FROM projects ORDER BY lower(name), id")
                    if int(p["id"]) in roles]
        owned = [p for p, r in roles.items() if r == "owner"]
        people = []
        if owned:
            marks = ", ".join(f":p{i}" for i in range(len(owned)))
            people = fetch_all(db, f"""SELECT DISTINCT u.id, u.login, u.avatar_url FROM users u
                                       JOIN project_members m ON m.user_id = u.id
                                       WHERE m.project_id IN ({marks}) AND m.status = 'approved'
                                       ORDER BY u.login""", {f"p{i}": p for i, p in enumerate(owned)})
    return {"projects": [{"id": int(p["id"]), "name": str(p["name"]), "role": roles.get(int(p["id"]), "")} for p in projects],
            "users": [{"id": int(u["id"]), "login": str(u["login"]), "avatar_url": str(u.get("avatar_url") or "")}
                      for u in people]}


def usage_report(db: Connection, user: dict, from_: str = "", to: str = "", project_id: int = 0,
                 user_id: int = 0, kind: str = "", group: str = "user", today: date | None = None) -> dict:
    """GET /api/usage. Raises ValueError for a bad filter, UsageNotFound / UsageForbidden for visibility."""
    group = group or "user"
    if group not in GROUPS:
        raise ValueError("group must be one of " + ", ".join(GROUPS) + ".")
    kind = (kind or "").strip()
    if kind and kind not in KINDS:
        raise ValueError("kind must be one of " + ", ".join(KINDS) + ".")
    start, end = period(from_, to, today)
    scope_ = scope(db, user, project_id, user_id)
    where, params = _filters(scope_, start, end, kind)
    merged, per_ticket = _merged(db, where, params)
    return {
        "from": start.isoformat(), "to": end.isoformat(), "group": group, "scope": scope_["kind"],
        "totals": _totals(db, where, params),
        "groups": _groups(db, group, where, params, start, end),
        "merged_tickets": merged,
        "tokens_per_merged_ticket": per_ticket,
        "top_tickets": _top_tickets(db, where, params),
        "project_totals": _project_totals(db, scope_["member_projects"], start, end, kind),
        "filters": _filter_options(db, user, scope_),
    }


# --- a project's agents ----------------------------------------------------------------------------------------

# Done tickets the agent handed in a pull request for, and tickets it gave a review verdict on. A review that also
# merged ends as 'merged', and one that approved with a comment as 'approved' (jobs.report_review).
_TICKET_COUNTS = """COUNT(DISTINCT r.ticket_key) FILTER (WHERE r.kind = 'implement' AND r.outcome = 'done'
                        AND t.status = 'done') AS tickets_done,
                    COUNT(DISTINCT r.ticket_key) FILTER (WHERE r.kind = 'review'
                        AND r.outcome IN ('approved', 'changes_requested', 'merged')) AS tickets_reviewed"""


def _contribution(row: dict) -> dict:
    return {"tickets_done": to_int(row["tickets_done"]), "tickets_reviewed": to_int(row["tickets_reviewed"]), **_num(row)}


def project_contributions(db: Connection, user: dict, project_id: int) -> dict:
    """What each agent (a person and the coding agent they run) did in the project, over all time.

    `agents` holds the rows scope() lets the viewer see: a member gets only their own. `totals` is the whole
    project for everyone; a ticket two agents worked on counts once there. The caller checks membership."""
    scope_ = scope(db, user, project_id)
    source = "job_runs r LEFT JOIN tickets t ON t.ticket_key = r.ticket_key"
    rows = fetch_all(db, f"""SELECT r.user_id, r.agent, MAX(u.login) AS login, MAX(u.avatar_url) AS avatar_url,
                               MAX(r.started_at) AS last_run_at, {_TICKET_COUNTS}, {_SUMS}
                             FROM {source} LEFT JOIN users u ON u.id = r.user_id
                             WHERE {scope_["where"]} GROUP BY r.user_id, r.agent""", scope_["params"])
    agents = [{
        "user": {"id": int(r["user_id"]), "login": str(r["login"] or ""), "avatar_url": str(r["avatar_url"] or "")},
        "agent": str(r["agent"]), "last_run_at": str(r["last_run_at"]), **_contribution(r),
    } for r in rows]
    agents.sort(key=lambda a: (-a["tickets_done"], -a["total"], a["user"]["login"].lower(), a["agent"]))
    totals = fetch_all(db, f"SELECT {_TICKET_COUNTS}, {_SUMS} FROM {source} WHERE r.project_id = :pid", {"pid": project_id})[0]
    return {"scope": scope_["kind"], "agents": agents, "totals": _contribution(totals)}


# --- a card's history ------------------------------------------------------------------------------------------

def _seconds(start: str, end: str) -> int | None:
    try:
        a = datetime.fromisoformat(start)
        b = datetime.fromisoformat(end)
    except ValueError:
        return None
    return max(0, int((b - a).total_seconds()))


def ticket_runs(db: Connection, key: str) -> dict:
    """Every job run of a ticket, oldest first, with who ran it and its usage. The caller checks membership."""
    from .jobs import usage_out

    rows = fetch_all(db, """SELECT r.*, u.login, u.avatar_url FROM job_runs r LEFT JOIN users u ON u.id = r.user_id
                            WHERE r.ticket_key = :k ORDER BY r.started_at, r.id""", {"k": key})
    runs = []
    total = _num({})
    for r in rows:
        usage = usage_out(r)
        ended = str(r.get("ended_at") or "")
        runs.append({
            "run_id": str(r["id"]), "kind": str(r["kind"]),
            "user": {"id": int(r["user_id"]), "login": str(r.get("login") or ""), "avatar_url": str(r.get("avatar_url") or "")},
            "machine": str(r.get("machine") or ""), "agent": str(r.get("agent") or ""), "model": usage["model"],
            "started_at": str(r["started_at"]), "ended_at": ended,
            "duration_seconds": _seconds(str(r["started_at"]), ended) if ended else None,
            "outcome": str(r.get("outcome") or "") or ("running" if not ended else ""),
            "usage": usage,
        })
        total["runs"] += 1
        if usage["source"] != "unavailable":
            total["measured_runs"] += 1
        elif r["kind"] != "merge":
            total["unmeasured_runs"] += 1
        for src, dst in (("input_tokens", "input"), ("output_tokens", "output"), ("cache_read_tokens", "cache_read"),
                         ("cache_write_tokens", "cache_write")):
            total[dst] += int(usage[src])
        total["total"] += int(usage["total_tokens"])
        if usage["cost_usd"] is not None:
            total["cost_usd"] = round((total["cost_usd"] or 0.0) + float(usage["cost_usd"]), 4)
    return {"key": key, "runs": runs, "totals": total}
