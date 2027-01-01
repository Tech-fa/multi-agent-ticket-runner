"""Token usage (services/usage.py, routers/usage.py): the numbers, who sees which rows, the dates, and a card's runs."""

from __future__ import annotations

from datetime import date

import pytest

from _api_fixtures import client, env  # noqa: F401
from _jobs_fixtures import member, project, ticket, user
from ticket_runner.db import memory_db, open_database
from ticket_runner.services import usage
from ticket_runner.services.tokens import create_token

TODAY = date(2026, 12, 16)
PERIOD = {"from": "2026-11-17", "to": "2026-12-16"}


def add_run(db, n, who, pid, key, kind, started, inp=0, out=0, cr=0, cw=0, cost=None, source="unavailable",
            model="", agent="claude", ended="", outcome=""):
    db.execute("""INSERT INTO job_runs (id, kind, project_id, ticket_key, user_id, machine, agent, model, started_at,
                     ended_at, outcome, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd,
                     usage_source)
                  VALUES (:id, :kind, :p, :k, :u, 'mbp', :agent, :model, :s, :e, :o, :i, :out, :cr, :cw, :cost, :src)""",
               {"id": f"run{n}", "kind": kind, "p": pid, "k": key, "u": int(who["id"]), "agent": agent, "model": model,
                "s": started, "e": ended, "o": outcome, "i": inp, "out": out, "cr": cr, "cw": cw, "cost": cost, "src": source})


def seed(db) -> dict:
    """Shop (olga owns; alice, bob members) and Other (carl owns). Six runs; the last is outside the period."""
    shop = project(db, "Shop", prefix="S")
    other = project(db, "Other", repo="acme/other", prefix="O")
    people = {n: user(db, n, g) for n, g in (("alice", 1), ("bob", 2), ("olga", 3), ("carl", 4))}
    people["boss"] = user(db, "boss", 9, admin=True)
    member(db, shop, people["olga"], "owner")
    member(db, shop, people["alice"])
    member(db, shop, people["bob"])
    member(db, other, people["carl"], "owner")
    ticket(db, shop, "S-1", "done")
    ticket(db, shop, "S-2", "in_review")
    ticket(db, shop, "S-3")
    ticket(db, other, "O-1", "done")
    p = people
    add_run(db, 1, p["alice"], shop, "S-1", "implement", "2026-12-10T10:00:00+00:00", 100, 10, 1000, 50, 0.5, "measured",
            "opus", ended="2026-12-10T10:30:00+00:00", outcome="done")
    add_run(db, 2, p["bob"], shop, "S-1", "review", "2026-12-11T09:00:00+00:00", 200, 20, source="self_reported",
            model="sonnet", agent="cursor", ended="2026-12-11T09:05:00+00:00", outcome="approved")
    add_run(db, 3, p["alice"], shop, "S-2", "implement", "2026-12-12T23:59:59+00:00", 300, 30, agent="codex")
    add_run(db, 4, p["olga"], shop, "S-1", "merge", "2026-12-12T08:00:00+00:00", agent="",
            ended="2026-12-12T08:00:20+00:00", outcome="merged")
    add_run(db, 5, p["carl"], other, "O-1", "implement", "2026-12-11T12:00:00+00:00", 1000, 100, cost=1.25,
            source="measured", model="opus")
    add_run(db, 6, p["alice"], shop, "S-3", "implement", "2026-11-01T10:00:00+00:00", 5000)
    return {"shop": shop, "other": other, **people}


@pytest.fixture
def world():
    db = memory_db()
    return {"db": db, **seed(db)}


def report(w, who, **kw):
    return usage.usage_report(w["db"], w[who], today=TODAY, **kw)


# --- the numbers ---------------------------------------------------------------------------------------------------

def test_admin_totals_groups_and_merged_tickets(world):
    r = report(world, "boss")
    assert (r["from"], r["to"], r["scope"]) == ("2026-11-17", "2026-12-16", "all")
    t = r["totals"]
    assert (t["runs"], t["input"], t["output"], t["cache_read"], t["cache_write"], t["total"]) == (5, 1600, 160, 1000, 50, 2810)
    assert t["cost_usd"] == 1.75 and t["cost_known_runs"] == 2
    assert t["by_source"] == {"measured": 2, "self_reported": 1, "unavailable": 2}
    by_user = {g["label"]: g for g in r["groups"]}
    assert [g["label"] for g in r["groups"]] == ["alice", "carl", "bob", "olga"]  # by total, descending
    assert by_user["alice"]["total"] == 1490 and by_user["alice"]["runs"] == 2 and by_user["alice"]["cost_usd"] == 0.5
    assert by_user["alice"]["key"] == world["alice"]["id"] and by_user["alice"]["avatar_url"].endswith("/u/1")
    assert by_user["bob"]["cost_usd"] is None
    # S-1 (1160 + 220 + 0) and O-1 (1100) are done; S-2 is not.
    assert r["merged_tickets"] == 2 and r["tokens_per_merged_ticket"] == 1240
    assert [(x["key"], x["total"], x["runs"]) for x in r["top_tickets"]] == [("S-1", 1380, 3), ("O-1", 1100, 1), ("S-2", 330, 1)]
    assert r["top_tickets"][0]["summary"] == "Do S-1" and r["project_totals"] == []
    assert {p["name"] for p in r["filters"]["projects"]} == {"Shop", "Other"}


def test_other_groupings(world):
    groups = {g: {x["key"]: x for x in report(world, "boss", group=g)["groups"]} for g in usage.GROUPS}
    assert groups["project"][world["shop"]]["label"] == "Shop" and groups["project"][world["shop"]]["total"] == 1710
    assert groups["ticket"]["S-1"]["label"] == "Do S-1" and "" not in groups["ticket"]
    assert {k: v["runs"] for k, v in groups["kind"].items()} == {"implement": 3, "review": 1, "merge": 1}
    assert groups["agent"][""]["label"] == "(unknown)" and groups["agent"]["codex"]["total"] == 330
    assert groups["model"]["opus"]["total"] == 2260 and groups["model"]["opus"]["cost_usd"] == 1.75
    days = report(world, "boss", group="day", from_="2026-12-10", to="2026-12-13")["groups"]
    assert [(d["key"], d["total"], d["runs"]) for d in days] == [
        ("2026-12-10", 1160, 1), ("2026-12-11", 1320, 2), ("2026-12-12", 330, 2), ("2026-12-13", 0, 0)]
    assert days[0]["input"] == 100 and days[0]["cache_read"] == 1000


def test_kind_and_project_filters(world):
    r = report(world, "boss", kind="review")
    assert r["totals"]["runs"] == 1 and r["totals"]["total"] == 220
    r = report(world, "boss", project_id=world["other"])
    assert r["totals"]["total"] == 1100
    r = report(world, "boss", user_id=int(world["bob"]["id"]))
    assert r["totals"]["total"] == 220
    with pytest.raises(ValueError, match="kind"):
        report(world, "boss", kind="chat")
    with pytest.raises(ValueError, match="group"):
        report(world, "boss", group="hour")


# --- dates ---------------------------------------------------------------------------------------------------------

def test_dates_are_inclusive_utc_days(world):
    one = report(world, "boss", from_="2026-12-11", to="2026-12-11")
    assert one["totals"]["runs"] == 2 and one["totals"]["total"] == 1320
    # 23:59:59 UTC on the 12th belongs to the 12th.
    assert report(world, "boss", from_="2026-12-12", to="2026-12-12")["totals"]["runs"] == 2
    assert report(world, "boss", from_="2026-12-13", to="2026-12-16")["totals"]["runs"] == 0
    old = report(world, "boss", from_="2026-11-01", to="2026-11-01")
    assert old["totals"]["total"] == 5000 and old["merged_tickets"] == 0 and old["tokens_per_merged_ticket"] is None
    # Only "to": the 30 days up to it.
    assert report(world, "boss", to="2026-11-20")["from"] == "2026-10-22"
    for bad in ({"from_": "2026-12-12", "to": "2026-12-11"}, {"from_": "12/11/2026"}, {"from_": "2020-01-01", "to": "2026-01-01"}):
        with pytest.raises(ValueError):
            report(world, "boss", **bad)


# --- visibility ----------------------------------------------------------------------------------------------------

def test_member_sees_only_their_rows_and_the_project_total(world):
    r = report(world, "alice")
    assert r["scope"] == "member"
    assert r["totals"]["runs"] == 2 and r["totals"]["total"] == 1490
    assert [g["label"] for g in r["groups"]] == ["alice"]  # no one else's group
    for g in ("project", "ticket", "kind", "agent", "model"):
        assert sum(x["total"] for x in report(world, "alice", group=g)["groups"]) == 1490
    assert [t["key"] for t in r["top_tickets"]] == ["S-1", "S-2"] and r["top_tickets"][0]["total"] == 1160
    assert r["merged_tickets"] == 1 and r["tokens_per_merged_ticket"] == 1160
    # The project's total, everyone's runs, as one number.
    (shop,) = r["project_totals"]
    assert shop["project_name"] == "Shop" and shop["runs"] == 4 and shop["total"] == 1710
    assert "groups" not in shop and r["filters"]["users"] == []
    assert [p["name"] for p in r["filters"]["projects"]] == ["Shop"]
    # Asking for someone else, or another project.
    with pytest.raises(usage.UsageForbidden):
        report(world, "alice", user_id=int(world["bob"]["id"]))
    assert report(world, "alice", user_id=int(world["alice"]["id"]))["totals"]["total"] == 1490
    with pytest.raises(usage.UsageNotFound):
        report(world, "alice", project_id=world["other"])
    r = report(world, "alice", project_id=world["shop"])
    assert r["totals"]["total"] == 1490 and r["project_totals"][0]["total"] == 1710


def test_owner_is_limited_to_their_projects(world):
    r = report(world, "olga")
    assert r["scope"] == "owner" and r["project_totals"] == []
    assert r["totals"]["runs"] == 4 and r["totals"]["total"] == 1710
    assert {g["label"] for g in r["groups"]} == {"alice", "bob", "olga"}
    assert r["merged_tickets"] == 1 and r["tokens_per_merged_ticket"] == 1380
    assert report(world, "olga", user_id=int(world["bob"]["id"]))["totals"]["total"] == 220
    assert report(world, "olga", user_id=int(world["carl"]["id"]))["totals"]["runs"] == 0
    assert {u["login"] for u in r["filters"]["users"]} == {"alice", "bob", "olga"}
    with pytest.raises(usage.UsageNotFound):
        report(world, "olga", project_id=world["other"])
    c = report(world, "carl")
    assert c["totals"]["total"] == 1100 and [g["label"] for g in c["groups"]] == ["carl"]


def test_a_left_member_sees_nothing_of_the_project(world):
    world["db"].execute("UPDATE project_members SET status = 'left' WHERE user_id = :u", {"u": int(world["bob"]["id"])})
    r = report(world, "bob")
    # Their own runs stay theirs; the project's totals do not.
    assert r["totals"]["total"] == 220 and r["project_totals"] == [] and r["filters"]["projects"] == []


# --- a project's agents --------------------------------------------------------------------------------------------

def contributions(w, who):
    r = usage.project_contributions(w["db"], w[who], w["shop"])
    return r, {(a["user"]["login"], a["agent"]): a for a in r["agents"]}


def test_contributions_count_tickets_and_tokens_per_agent_over_all_time(world):
    r, by = contributions(world, "olga")
    assert r["scope"] == "owner"
    # alice runs two agents: one entry each. The run of 2026-11-01 counts too. The most tickets done come first.
    assert [(a["user"]["login"], a["agent"]) for a in r["agents"]] == [
        ("alice", "claude"), ("alice", "codex"), ("bob", "cursor"), ("olga", "")]
    claude = by["alice", "claude"]
    assert (claude["tickets_done"], claude["tickets_reviewed"], claude["runs"], claude["total"]) == (1, 0, 2, 6160)
    assert claude["last_run_at"] == "2026-12-10T10:00:00+00:00" and claude["user"]["avatar_url"].endswith("/u/1")
    # S-2 is still in review.
    assert (by["alice", "codex"]["tickets_done"], by["alice", "codex"]["total"]) == (0, 330)
    # A review or a merge of a done ticket is not a ticket done.
    assert (by["bob", "cursor"]["tickets_done"], by["bob", "cursor"]["tickets_reviewed"]) == (0, 1)
    assert (by["olga", ""]["tickets_done"], by["olga", ""]["tickets_reviewed"]) == (0, 0)
    t = r["totals"]
    assert (t["tickets_done"], t["tickets_reviewed"], t["runs"], t["total"]) == (1, 1, 5, 6710)
    assert contributions(world, "boss")[0]["agents"] == r["agents"]


def test_contributions_count_a_ticket_once_per_agent_and_once_in_the_totals(world):
    db, shop = world["db"], world["shop"]
    # alice's agent reworks S-1, bob's agent hands it in as well, and a released run of S-1 is no ticket done.
    for n, who, agent, outcome in ((7, "alice", "claude", "done"), (8, "bob", "cursor", "done"), (9, "bob", "grok", "released")):
        add_run(db, n, world[who], shop, "S-1", "implement", "2026-12-13T10:00:00+00:00", 1, agent=agent,
                ended="2026-12-13T11:00:00+00:00", outcome=outcome)
    r, by = contributions(world, "olga")
    assert by["alice", "claude"]["tickets_done"] == 1 and by["bob", "cursor"]["tickets_done"] == 1
    assert by["bob", "grok"]["tickets_done"] == 0 and by["bob", "grok"]["total"] == 1
    assert r["totals"]["tickets_done"] == 1


def test_contributions_count_a_review_that_also_merged(world):
    db, shop = world["db"], world["shop"]
    for n, key, outcome in ((7, "S-1", "merged"), (8, "S-2", "changes_requested"), (9, "S-3", "released")):
        add_run(db, n, world["alice"], shop, key, "review", "2026-12-13T10:00:00+00:00",
                ended="2026-12-13T11:00:00+00:00", outcome=outcome)
    r, by = contributions(world, "olga")
    assert by["alice", "claude"]["tickets_reviewed"] == 2
    assert r["totals"]["tickets_reviewed"] == 2  # bob approved S-1 as well


def coverage(row):
    return row["measured_runs"], row["unmeasured_runs"]


def test_contributions_count_the_jobs_without_usage(world):
    db, shop = world["db"], world["shop"]
    add_run(db, 7, world["bob"], shop, "S-1", "implement", "2026-12-13T10:00:00+00:00", agent="grok", outcome="released")
    add_run(db, 8, world["bob"], shop, "S-1", "review", "2026-12-13T11:00:00+00:00", agent="cursor", outcome="expired")
    r, by = contributions(world, "olga")
    assert coverage(by["bob", "grok"]) == (0, 1)
    assert coverage(by["bob", "cursor"]) == (1, 1) and by["bob", "cursor"]["total"] == 220
    assert coverage(by["olga", ""]) == (0, 0)  # a merge uses no agent
    # With the runs of the seed without usage: codex on S-2 and the one of 2026-11-01.
    assert coverage(r["totals"]) == (2, 4)


def test_the_usage_report_counts_the_jobs_without_usage(world):
    r = report(world, "boss", group="agent")
    assert coverage(r["totals"]) == (3, 1)
    assert {g["key"]: coverage(g) for g in r["groups"]} == {"claude": (2, 0), "cursor": (1, 0), "codex": (0, 1), "": (0, 0)}
    assert {t["key"]: coverage(t) for t in r["top_tickets"]} == {"S-1": (2, 0), "S-2": (0, 1), "O-1": (1, 0)}


def test_tokens_per_merged_ticket_is_unknown_when_no_run_was_measured(world):
    world["db"].execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'S-2'")
    r = report(world, "boss", user_id=int(world["alice"]["id"]), from_="2026-12-12")
    assert r["merged_tickets"] == 1 and r["tokens_per_merged_ticket"] is None


def test_a_member_sees_their_own_agents_and_the_project_totals(world):
    r, by = contributions(world, "bob")
    assert r["scope"] == "member" and set(by) == {("bob", "cursor")}
    assert r["totals"] == contributions(world, "olga")[0]["totals"]


# --- the API -------------------------------------------------------------------------------------------------------

@pytest.fixture
def api(client):
    db = open_database()
    try:
        w = seed(db)
        heads = {}
        for name in ("alice", "bob", "olga", "carl", "boss"):
            _, token = create_token(db, int(w[name]["id"]), name + "-laptop")
            heads[name] = {"Authorization": "Bearer " + token}
    finally:
        db.close()
    return {"client": client, "h": heads, **w}


def test_usage_endpoint_and_visibility(api):
    c, h = api["client"], api["h"]
    r = c.get("/api/usage", params=PERIOD, headers=h["boss"])
    assert r.status_code == 200, r.text
    assert r.json()["totals"]["total"] == 2810
    r = c.get("/api/usage", params={**PERIOD, "group": "user"}, headers=h["alice"]).json()
    assert [g["label"] for g in r["groups"]] == ["alice"] and r["project_totals"][0]["total"] == 1710
    assert c.get("/api/usage", params={**PERIOD, "user_id": api["bob"]["id"]}, headers=h["alice"]).status_code == 403
    assert c.get("/api/usage", params={**PERIOD, "project_id": api["other"]}, headers=h["olga"]).status_code == 404
    assert c.get("/api/usage", params={"from": "nope"}, headers=h["boss"]).status_code == 400
    assert c.get("/api/usage", params={**PERIOD, "group": "x"}, headers=h["boss"]).status_code == 400
    r = c.get("/api/usage", params={"from": "2026-12-10", "to": "2026-12-12", "group": "day"}, headers=h["olga"]).json()
    assert [d["total"] for d in r["groups"]] == [1160, 220, 330]
    from fastapi.testclient import TestClient

    assert TestClient(c.app).get("/api/usage").status_code == 401


def test_contributions_endpoint(api):
    c, h = api["client"], api["h"]
    url = f"/api/projects/{api['shop']}/contributions"
    r = c.get(url, headers=h["olga"])
    assert r.status_code == 200, r.text
    assert len(r.json()["agents"]) == 4 and r.json()["totals"]["tickets_done"] == 1
    assert [a["user"]["login"] for a in c.get(url, headers=h["bob"]).json()["agents"]] == ["bob"]
    assert c.get(url, headers=h["carl"]).status_code == 404
    assert c.get("/api/projects/9999/contributions", headers=h["boss"]).status_code == 404


def test_ticket_runs_for_the_card_history(api):
    c, h = api["client"], api["h"]
    r = c.get("/api/tickets/S-1/runs", headers=h["bob"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["run_id"] for x in body["runs"]] == ["run1", "run2", "run4"]
    first = body["runs"][0]
    assert first["kind"] == "implement" and first["user"]["login"] == "alice" and first["agent"] == "claude"
    assert first["model"] == "opus" and first["duration_seconds"] == 1800 and first["outcome"] == "done"
    assert first["usage"]["total_tokens"] == 1160 and first["usage"]["source"] == "measured"
    assert body["runs"][2]["duration_seconds"] == 20 and body["runs"][2]["usage"]["source"] == "unavailable"
    # The merge ran no agent: it used 0 tokens, which is not the same as not measured.
    assert body["totals"] == {"runs": 3, "measured_runs": 2, "unmeasured_runs": 0, "input": 300, "output": 30, "cache_read": 1000, "cache_write": 50,
                              "total": 1380, "cost_usd": 0.5}
    running = c.get("/api/tickets/S-2/runs", headers=h["alice"]).json()["runs"][0]
    assert running["outcome"] == "running" and running["duration_seconds"] is None
    assert c.get("/api/tickets/S-1/runs", headers=h["carl"]).status_code == 404  # not in Shop
    assert c.get("/api/tickets/S-9/runs", headers=h["boss"]).status_code == 404
    assert c.get("/api/tickets/O-1/runs", headers=h["boss"]).json()["totals"]["total"] == 1100
