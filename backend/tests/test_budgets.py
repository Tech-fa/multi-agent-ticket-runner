"""Token budgets (services/budgets.py, routers/budgets.py, the next_job backstop): calendar windows in the user's
timezone, what counts as used, the soft limit, and who may read or set it."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

import test_jobs
from _api_fixtures import client, env, login_as, new_client, sign_in  # noqa: F401
from _github_fixtures import app_env, repo_routes  # noqa: F401
from _jobs_fixtures import REPO, at, member, project, ticket, user
from _pg_fixtures import new_database
from test_jobs import db, dbpath, team  # noqa: F401
from ticket_runner.db import connect, fetch_all, fetch_value, forget_migrations, memory_db, migrate_locked, open_database
from ticket_runner.services import budgets, jobs
from ticket_runner.services.tokens import create_token


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


# --- windows ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("period, tz, now, start, end", [
    # UTC: 2026-12-16 is a Wednesday.
    ("day", "UTC", utc(2026, 12, 16, 10), "2026-12-16T00:00:00+00:00", "2026-12-17T00:00:00+00:00"),
    ("week", "UTC", utc(2026, 12, 16, 10), "2026-12-14T00:00:00+00:00", "2026-12-21T00:00:00+00:00"),
    ("week", "UTC", utc(2026, 12, 14, 0), "2026-12-14T00:00:00+00:00", "2026-12-21T00:00:00+00:00"),  # Monday 00:00
    ("week", "UTC", utc(2026, 12, 20, 23, 59, 59), "2026-12-14T00:00:00+00:00", "2026-12-21T00:00:00+00:00"),
    ("month", "UTC", utc(2026, 12, 31, 23, 59), "2026-12-01T00:00:00+00:00", "2027-01-01T00:00:00+00:00"),
    ("month", "UTC", utc(2027, 2, 10), "2027-02-01T00:00:00+00:00", "2027-03-01T00:00:00+00:00"),
    ("month", "UTC", utc(2028, 2, 29, 12), "2028-02-01T00:00:00+00:00", "2028-03-01T00:00:00+00:00"),  # leap year
    # New York: still the 15th at 03:00 UTC on the 16th (EST, UTC-5).
    ("day", "America/New_York", utc(2026, 12, 16, 3), "2026-12-15T05:00:00+00:00", "2026-12-16T05:00:00+00:00"),
    # DST starts 2026-03-08 at 02:00: a 23-hour day, and the week that holds it.
    ("day", "America/New_York", utc(2026, 3, 8, 12), "2026-03-08T05:00:00+00:00", "2026-03-09T04:00:00+00:00"),
    ("week", "America/New_York", utc(2026, 3, 8, 12), "2026-03-02T05:00:00+00:00", "2026-03-09T04:00:00+00:00"),
    # DST ends 2026-11-01 at 02:00: a 25-hour day; November starts in EDT and ends in EST.
    ("day", "America/New_York", utc(2026, 11, 1, 12), "2026-11-01T04:00:00+00:00", "2026-11-02T05:00:00+00:00"),
    ("month", "America/New_York", utc(2026, 11, 15), "2026-11-01T04:00:00+00:00", "2026-12-01T05:00:00+00:00"),
    # Tokyo (UTC+9, no DST): 16:00 UTC on Feb 28 2027 is already March 1 there.
    ("day", "Asia/Tokyo", utc(2026, 12, 16, 16), "2026-12-16T15:00:00+00:00", "2026-12-17T15:00:00+00:00"),
    ("month", "Asia/Tokyo", utc(2027, 2, 28, 16), "2027-02-28T15:00:00+00:00", "2027-03-31T15:00:00+00:00"),
    ("month", "Asia/Tokyo", utc(2028, 2, 28, 16), "2028-01-31T15:00:00+00:00", "2028-02-29T15:00:00+00:00"),  # leap Feb
    ("week", "Asia/Tokyo", utc(2026, 12, 20, 15), "2026-12-20T15:00:00+00:00", "2026-12-27T15:00:00+00:00"),  # Mon 00:00 JST
])
def test_period_window(period, tz, now, start, end):
    assert budgets.period_window(period, tz, now) == (start, end)


def test_period_window_rejects_a_bad_period():
    with pytest.raises(ValueError):
        budgets.period_window("year", "UTC", utc(2026, 1, 1))


# --- used, exceeded -----------------------------------------------------------------------------------------------

def add_run(db, n, who, pid, started, inp=0, out=0, cr=0, cw=0, machine="mbp", ended="", source="measured", kind="implement"):
    db.execute("""INSERT INTO job_runs (id, kind, project_id, ticket_key, user_id, machine, agent, started_at, ended_at,
                     input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, usage_source)
                  VALUES (:id, :kind, :p, '', :u, :m, 'claude', :s, :e, :i, :o, :cr, :cw, :src)""",
               {"id": f"run{n}", "kind": kind, "p": pid, "u": int(who["id"]), "m": machine, "s": started, "e": ended,
                "i": inp, "o": out, "cr": cr, "cw": cw, "src": source})


@pytest.fixture
def people():
    db = memory_db()
    shop, other = project(db, "Shop", prefix="S"), project(db, "Other", repo="acme/other", prefix="O")
    alice, bob = user(db, "alice", 1), user(db, "bob", 2)
    return {"db": db, "shop": shop, "other": other, "alice": alice, "bob": bob}


NOW = utc(2026, 12, 16, 10)  # a Wednesday


def test_used_sums_the_users_runs_in_the_window(people):
    db, a, b = people["db"], people["alice"], people["bob"]
    add_run(db, 1, a, people["shop"], "2026-12-14T00:00:00+00:00", 100, 10, 1000, 50, ended="2026-12-14T01:00:00+00:00")
    add_run(db, 2, a, people["other"], "2026-12-15T09:00:00+00:00", 200, 20, machine="desktop", source="self_reported",
            ended="2026-12-15T09:30:00+00:00")
    add_run(db, 3, a, people["shop"], "2026-12-16T09:00:00+00:00", 300, 30, 3000)  # open: its last heartbeat's totals
    add_run(db, 4, a, people["shop"], "2026-12-13T23:59:59+00:00", 9999)  # last week
    add_run(db, 5, b, people["shop"], "2026-12-15T09:00:00+00:00", 7777)  # someone else
    shop, other = people["shop"], people["other"]
    budgets.set_budget(db, int(a["id"]), shop, 10_000, "week", "UTC", now=NOW)
    s = budgets.budget_status(db, int(a["id"]), shop, NOW)
    assert s["breakdown"] == {"input": 400, "output": 40, "cache_read": 4000, "cache_write": 50}
    assert (s["used"], s["remaining"], s["exceeded"], s["runs"]) == (4490, 5510, False, 2)
    assert (s["window_start"], s["resets_at"]) == ("2026-12-14T00:00:00+00:00", "2026-12-21T00:00:00+00:00")
    assert s["summary"] == "4.5k of 10k this week; resets Mon 00:00 UTC"
    assert budgets.budget_status(db, int(a["id"]), other, NOW)["used"] == 220  # only the other project's run
    # In Tokyo the week started at 15:00 UTC on Sunday the 13th: run 4 counts too.
    budgets.set_budget(db, int(a["id"]), shop, 10_000, "week", "Asia/Tokyo", now=NOW)
    s = budgets.budget_status(db, int(a["id"]), shop, NOW)
    assert s["used"] == 4490 + 9999 and s["exceeded"] is True and s["remaining"] == 0
    assert s["resets_at_local"] == "2026-12-21T00:00:00+09:00"


def test_exceeded_when_used_equals_the_limit(people):
    db, a = people["db"], people["alice"]
    add_run(db, 1, a, people["shop"], "2026-12-16T09:00:00+00:00", 600, 400)
    pid = people["shop"]
    budgets.set_budget(db, int(a["id"]), pid, 1001, "day", "UTC", now=NOW)
    assert budgets.budget_status(db, int(a["id"]), pid, NOW)["exceeded"] is False
    budgets.set_budget(db, int(a["id"]), pid, 1000, "day", "UTC", now=NOW)
    s = budgets.budget_status(db, int(a["id"]), pid, NOW)
    assert s["exceeded"] is True and s["remaining"] == 0
    assert budgets.budget_message(s) == "Token budget reached: 1.0k of 1.0k today; resets Thu 00:00 UTC"


def test_no_budget_is_unlimited(people):
    db, a = people["db"], people["alice"]
    add_run(db, 1, a, people["shop"], "2026-12-16T09:00:00+00:00", 10**9)
    pid = people["shop"]
    s = budgets.budget_status(db, int(a["id"]), pid, NOW)
    assert (s["max_tokens"], s["remaining"], s["exceeded"], s["used"]) == (None, None, False, 10**9)
    assert (s["period"], s["timezone"]) == ("week", "UTC")
    budgets.set_budget(db, int(a["id"]), pid, 5, "month", "Europe/Berlin", now=NOW)
    s = budgets.set_budget(db, int(a["id"]), pid, None, "month", "Europe/Berlin", now=NOW)  # remove the limit
    assert s["max_tokens"] is None and s["exceeded"] is False and s["timezone"] == "Europe/Berlin"


@pytest.mark.parametrize("max_tokens, period, tz", [
    (0, "day", "UTC"), (-5, "day", "UTC"), (10**12 + 1, "day", "UTC"), (1.5, "day", "UTC"), ("100", "day", "UTC"),
    (True, "day", "UTC"), (100, "year", "UTC"), (100, "", "UTC"), (100, "day", "Mars/Olympus"), (100, "day", ""),
    (100, "day", "../../etc/passwd"), (100, "day", None),
])
def test_set_budget_validates(people, max_tokens, period, tz):
    with pytest.raises(ValueError):
        budgets.set_budget(people["db"], int(people["alice"]["id"]), people["shop"], max_tokens, period, tz)


def test_set_budget_accepts_the_edges(people):
    db, uid, pid = people["db"], int(people["alice"]["id"]), people["shop"]
    assert budgets.set_budget(db, uid, pid, 1, "day", "UTC")["max_tokens"] == 1
    assert budgets.set_budget(db, uid, pid, 10**12, "month", "America/New_York")["max_tokens"] == 10**12


# --- the next_job backstop ----------------------------------------------------------------------------------------

def spend(db, who, pid, tokens, n=1):
    add_run(db, f"spent{n}", who, pid, "2026-12-16T09:00:00+00:00", tokens, ended="2026-12-16T09:30:00+00:00")


def test_next_job_refuses_token_jobs_when_exceeded(team):
    db, alice, bob = team["db"], team["alice"], team["bob"]
    ticket(db, team["pid"], "S-1")
    db.execute("""INSERT INTO drafts (project_id, requirement_ids, note, status, created_at, updated_at)
                  VALUES (:p, 'FR-1', '', 'queued', '2026-01-01', '2026-01-01')""", {"p": team["pid"]})
    test_jobs.in_review(db, team["pid"], "S-9", bob)
    budgets.set_budget(db, int(alice["id"]), team["pid"], 1000, "day", "UTC", now=at(0))
    spend(db, alice, team["pid"], 1000)
    for kinds in (None, ["implement"], ["review"], ["draft"]):
        with pytest.raises(jobs.BudgetExceeded) as e:
            test_jobs.nxt(db, alice, **({"kinds": kinds} if kinds else {}))
        assert e.value.status["exceeded"] is True and "Token budget reached" in str(e.value)
    assert test_jobs.nxt(db, alice, kinds=["merge"]) is None  # only merges asked for: no budget question
    # Alice is over budget (limited), so she does not block author self-review; bob reviews his own S-9.
    db.execute("DELETE FROM agent_presence")  # alice's failed handout still registered presence
    assert test_jobs.nxt(db, bob)["kind"] == "review"


def test_next_job_still_hands_out_merges_when_exceeded(team):
    db, olga = team["db"], team["olga"]
    test_jobs.approved(team)
    ticket(db, team["pid"], "S-2")
    budgets.set_budget(db, int(olga["id"]), team["pid"], 10, "week", "UTC", now=at(0))
    spend(db, olga, team["pid"], 50)
    job = test_jobs.nxt(db, olga, now=at(11))
    assert job["kind"] == "merge" and job["ticket"]["key"] == "S-1"
    with pytest.raises(jobs.BudgetExceeded):  # the implementation of S-2 waits for the reset
        test_jobs.nxt(db, olga, now=at(12))


def test_raising_the_budget_unblocks_at_once(team):
    db, alice = team["db"], team["alice"]
    ticket(db, team["pid"], "S-1")
    budgets.set_budget(db, int(alice["id"]), team["pid"], 100, "day", "UTC", now=at(0))
    spend(db, alice, team["pid"], 500)
    with pytest.raises(jobs.BudgetExceeded):
        test_jobs.nxt(db, alice)
    budgets.set_budget(db, int(alice["id"]), team["pid"], 501, "day", "UTC", now=at(1))
    assert test_jobs.nxt(db, alice)["kind"] == "implement"


def test_the_next_period_unblocks(team):
    db, alice = team["db"], team["alice"]
    ticket(db, team["pid"], "S-1")
    budgets.set_budget(db, int(alice["id"]), team["pid"], 100, "day", "UTC", now=at(0))
    spend(db, alice, team["pid"], 500)
    with pytest.raises(jobs.BudgetExceeded):
        test_jobs.nxt(db, alice)
    assert test_jobs.nxt(db, alice, now=utc(2026, 12, 17, 0, 0, 1))["kind"] == "implement"


def test_next_job_can_still_work_in_another_project(team):
    db, alice = team["db"], team["alice"]
    other = project(db, "Other", repo="acme/other", prefix="O")
    member(db, other, alice)
    ticket(db, other, "O-1")
    ticket(db, team["pid"], "S-9")
    budgets.set_budget(db, int(alice["id"]), team["pid"], 100, "day", "UTC", now=at(0))
    spend(db, alice, team["pid"], 500)
    with pytest.raises(jobs.BudgetExceeded):
        test_jobs.nxt(db, alice, project_id=team["pid"])
    job = test_jobs.nxt(db, alice, project_id=other)
    assert job["kind"] == "implement" and job["ticket"]["key"] == "O-1"


# --- the API ------------------------------------------------------------------------------------------------------

@pytest.fixture
def shop(client, app_env):  # noqa: F811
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
        for login, gid in (("alice", 1), ("bob", 2)):
            u = user(db, login, gid)
            _, token = create_token(db, int(u["id"]), login + "-laptop")
            people[login] = {"id": int(u["id"]), "h": {"Authorization": "Bearer " + token}}
            member(db, pid, {"id": people[login]["id"]})
        ticket(db, pid, "S-1")
    finally:
        db.close()
    return {"pid": pid, "admin": h, **people}


def test_api_own_budget_get_and_put(client, shop, monkeypatch):
    a, pid = shop["alice"]["h"], shop["pid"]
    base = f"/api/projects/{pid}/budget"
    r = client.get(base, headers=a)
    assert r.status_code == 200 and r.json()["max_tokens"] is None and r.json()["exceeded"] is False
    assert client.put(base, json={"max_tokens": 2_000_000, "period": "week", "timezone": "Europe/Berlin"},
                      headers=a).status_code == 403
    alice = new_client(client)
    ah = login_as(alice, monkeypatch, "alice", 1)
    r = alice.put(base, json={"max_tokens": 2_000_000, "period": "week", "timezone": "Europe/Berlin"}, headers=ah)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["max_tokens"], body["period"], body["timezone"], body["project_id"]) == (
        2_000_000, "week", "Europe/Berlin", pid)
    assert body["notice"] == "Saved the token budget." and body["resets_at_local"].endswith("T00:00:00+01:00")
    assert set(body["breakdown"]) == {"input", "output", "cache_read", "cache_write"}
    assert client.get(base, headers=shop["bob"]["h"]).json()["max_tokens"] is None  # only her own
    for bad in ({"max_tokens": 0, "period": "week", "timezone": "UTC"}, {"max_tokens": 5, "period": "year", "timezone": "UTC"},
                {"max_tokens": 5, "period": "week", "timezone": "Nowhere/City"}, {"period": "week"}):
        r = alice.put(base, json=bad, headers=ah)
        assert r.status_code == 400 and r.json()["error"], bad
    r = alice.put(base, json={"max_tokens": None}, headers=ah)  # period and timezone kept
    assert r.status_code == 200 and r.json()["max_tokens"] is None and r.json()["timezone"] == "Europe/Berlin"
    assert r.json()["notice"] == "Removed the token limit."
    assert new_client(client).get(base).status_code == 401


def test_api_user_budget_admin_reads_member_cannot(client, shop):
    a, b, pid = shop["alice"], shop["bob"], shop["pid"]
    from ticket_runner.services.budgets import set_budget
    db = open_database()
    try:
        set_budget(db, a["id"], pid, 500, "day", "UTC")
    finally:
        db.close()
    r = client.get(f"/api/projects/{pid}/users/{a['id']}/budget", headers=shop["admin"])
    assert r.status_code == 200 and r.json()["max_tokens"] == 500
    assert client.get(f"/api/projects/{pid}/users/{a['id']}/budget", headers=b["h"]).status_code == 403
    assert client.get(f"/api/projects/{pid}/users/{a['id']}/budget", headers=a["h"]).status_code == 200  # her own
    assert client.get(f"/api/projects/{pid}/users/99999/budget", headers=shop["admin"]).status_code == 404
    assert client.put(f"/api/projects/{pid}/users/{a['id']}/budget", json={"max_tokens": 1},
                      headers=shop["admin"]).status_code in (404, 405)


def test_api_jobs_next_answers_429_with_the_budget(client, shop):
    a, pid = shop["alice"], shop["pid"]
    from ticket_runner.services.budgets import set_budget
    db = open_database()
    try:
        set_budget(db, a["id"], pid, 10, "month", "UTC")
    finally:
        db.close()
    db = open_database()
    try:
        add_run(db, 1, {"id": a["id"]}, shop["pid"], budgets._stamp(datetime.now(timezone.utc)), 10)
    finally:
        db.close()
    r = client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a["h"])
    assert r.status_code == 429, r.text
    body = r.json()
    assert body["reason"] == "budget" and body["budget"]["exceeded"] is True and body["budget"]["used"] == 10
    assert body["error"].startswith("Token budget reached: 10 of 10 this month; resets ")
    assert int(r.headers["Retry-After"]) >= 1
    # Bob is not limited; raising Alice's budget unblocks her at once.
    assert client.post("/api/jobs/next", json={"machine": "box", "agent": "codex"}, headers=shop["bob"]["h"]).status_code == 200
    from ticket_runner.services.budgets import set_budget
    db = open_database()
    try:
        set_budget(db, a["id"], pid, 1000, "month", "UTC")
    finally:
        db.close()
    assert client.post("/api/jobs/next", json={"machine": "mbp", "agent": "claude"}, headers=a["h"]).status_code == 204


# --- upgrading a database that still has one budget row per user ---------------------------------------------

OLD_USER_BUDGETS = """CREATE TABLE user_budgets (
        user_id BIGINT PRIMARY KEY,
        max_tokens BIGINT,
        period TEXT NOT NULL DEFAULT 'week',
        timezone TEXT NOT NULL DEFAULT 'UTC',
        updated_at TEXT NOT NULL DEFAULT ''
    )"""


def _budget_pk(db) -> list[str]:
    rows = fetch_all(db, """SELECT a.attname AS name
                            FROM pg_index i
                            JOIN pg_class t ON t.oid = i.indrelid
                            JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, n) ON true
                            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
                            WHERE t.relname = 'user_budgets' AND i.indisprimary
                            ORDER BY n""")
    return [str(r["name"]) for r in rows]


def _replace_with_old_user_budgets(db, version: int) -> None:
    db.execute("DROP TABLE user_budgets")
    db.execute(OLD_USER_BUDGETS)
    db.execute("UPDATE schema_version SET version = :v WHERE id = 1", {"v": version})


def test_migrate_lets_an_empty_old_budget_table_save_per_project():
    """A database from before per-project budgets, with no saved limit: GET worked, PUT hit ON CONFLICT."""
    url = new_database(empty=True)
    db = connect(url)
    try:
        migrate_locked(db)
        _replace_with_old_user_budgets(db, 1)
    finally:
        db.close()
    forget_migrations()
    db = open_database(url)
    try:
        assert _budget_pk(db) == ["user_id", "project_id"]
        assert budgets.set_budget(db, 1, 1, 10_000_000, "week", "America/Toronto")["max_tokens"] == 10_000_000
    finally:
        db.close()


def test_migrate_repairs_a_budget_table_whose_primary_key_stayed_user_id():
    """schema_version already moved on, but ADD COLUMN project_id left PRIMARY KEY (user_id)."""
    url = new_database()
    db = open_database(url)
    try:
        db.execute("ALTER TABLE user_budgets DROP CONSTRAINT user_budgets_pkey")
        db.execute("ALTER TABLE user_budgets ADD PRIMARY KEY (user_id)")
        db.execute("UPDATE schema_version SET version = 7 WHERE id = 1")
        assert _budget_pk(db) == ["user_id"]
    finally:
        db.close()
    forget_migrations()
    db = open_database(url)
    try:
        assert _budget_pk(db) == ["user_id", "project_id"]
        shop = project(db, "Shop")
        other = project(db, "Other", repo="acme/other", prefix="O")
        alice = user(db, "alice", 1)
        member(db, shop, alice)
        member(db, other, alice)
        budgets.set_budget(db, int(alice["id"]), shop, 10_000_000, "week", "America/Toronto")
        budgets.set_budget(db, int(alice["id"]), other, 2_000_000, "week", "UTC")
        assert budgets.get_budget(db, int(alice["id"]), shop)["max_tokens"] == 10_000_000
        assert budgets.get_budget(db, int(alice["id"]), other)["max_tokens"] == 2_000_000
    finally:
        db.close()


def test_migrate_copies_an_old_budget_row_onto_each_project():
    url = new_database()
    db = open_database(url)
    try:
        shop = project(db, "Shop")
        other = project(db, "Other", repo="acme/other", prefix="O")
        alice = user(db, "alice", 1)
        member(db, shop, alice)
        member(db, other, alice)
        uid = int(alice["id"])
        _replace_with_old_user_budgets(db, 1)
        db.execute("""INSERT INTO user_budgets (user_id, max_tokens, period, timezone, updated_at)
                      VALUES (:u, 5000000, 'week', 'UTC', '')""", {"u": uid})
    finally:
        db.close()
    forget_migrations()
    db = open_database(url)
    try:
        assert _budget_pk(db) == ["user_id", "project_id"]
        assert fetch_value(db, "SELECT COUNT(*) FROM user_budgets WHERE user_id = :u", {"u": uid}) == 2
        assert budgets.get_budget(db, uid, shop)["max_tokens"] == 5_000_000
        assert budgets.get_budget(db, uid, other)["max_tokens"] == 5_000_000
        assert budgets.set_budget(db, uid, shop, 10_000_000, "week", "America/Toronto")["max_tokens"] == 10_000_000
    finally:
        db.close()

