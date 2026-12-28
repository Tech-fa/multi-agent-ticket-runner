"""Needs you rows for tickets that wait for a GitHub approval, and the sooner re-read after an approval webhook."""

from __future__ import annotations

import json

from ticket_runner.config import now_iso
from ticket_runner.db import open_database
from ticket_runner.services import github_sync, jobs

from _api_fixtures import client, env, join_and_approve, login_as, make_project, new_client, sign_in  # noqa: F401
from _github_fixtures import INSTALLATION  # noqa: F401
from _jobs_fixtures import REPO, SHA, app, at, changed, member, pr_obj, pr_routes, project, review, row, ticket, user

PR = f"https://github.com/{REPO}/pull/5"
PR6 = f"https://github.com/{REPO}/pull/6"
CODEOWNERS = "cli/ @olga\ndeploy/ @olga\n.github/ @olga\n"
WAIT_NOTE = "Waiting for olga to approve on GitHub: this change touches protected files (cli/trun_cli/main.py)"


def _store_waiting_pr(db, number: int, *, author: str = "alice", reviewers: list[str] | None = None,
                      files: list[str] | None = None, decision: str = "REVIEW_REQUIRED") -> None:
    now = now_iso()
    db.execute(
        """INSERT INTO pr_state (repo, number, head_ref, head_sha, state, merged, mergeable, author_login, reviews, checks,
                                 updated_at, mergeable_state, review_decision, requested_reviewers, files)
           VALUES (:repo, :n, :ref, :sha, 'open', 0, 1, :author, :reviews, :checks, :now, 'blocked', :decision, :reviewers, :files)
           ON CONFLICT (repo, number) DO UPDATE SET author_login = excluded.author_login, mergeable_state = 'blocked',
             review_decision = excluded.review_decision, requested_reviewers = excluded.requested_reviewers,
             files = excluded.files, updated_at = excluded.updated_at""",
        {"repo": REPO, "n": number, "ref": "S-1", "sha": SHA, "author": author,
         "reviews": json.dumps({"approved": ["bob"], "changes_requested": [], "by_user": {}}),
         "checks": json.dumps({"total": 1, "pending": 0, "success": 1, "failure": 0, "names_failed": [], "runs": {}, "urls": {}}),
         "now": now, "decision": decision, "reviewers": json.dumps(reviewers if reviewers is not None else ["olga"]),
         "files": json.dumps(files if files is not None else ["cli/trun_cli/main.py"])},
    )


def _wait_on_ticket(db, key: str, pr_urls: str, author_id: int, epic: str = "") -> None:
    db.execute(
        """UPDATE tickets SET status = 'in_review', owner_wait_note = :n, pr_urls = :u, author_user_id = :a,
                  approved_head_sha = :sha, ci_state = 'passed', epic = :e WHERE ticket_key = :k""",
        {"n": WAIT_NOTE, "u": pr_urls, "a": author_id, "sha": SHA, "e": epic, "k": key},
    )


def _github_rows(payload: dict) -> list[dict]:
    return [row for row in payload["needs_you"] if row["kind"] == "github_approve"]


def _team(client, monkeypatch):
    admin = client
    ah = sign_in(admin)
    pid = make_project(admin, ah, name="Shop", key_prefix="S", needs_design=False)
    alice = new_client(admin)
    bob = new_client(admin)
    olga = new_client(admin)
    al_h = login_as(alice, monkeypatch, "alice", 31)
    bo_h = login_as(bob, monkeypatch, "bob", 32)
    ol_h = login_as(olga, monkeypatch, "olga", 33)
    alice_id = join_and_approve(alice, al_h, admin, ah, pid)
    join_and_approve(bob, bo_h, admin, ah, pid)
    join_and_approve(olga, ol_h, admin, ah, pid, role="owner")
    key = admin.post(f"/api/projects/{pid}/tickets", json={"summary": "CLI change"}, headers=ah).json()["key"]
    db = open_database()
    db.execute("UPDATE projects SET github_repo = :r, installation_id = :i, codeowners = :c WHERE id = :id",
               {"r": REPO, "i": INSTALLATION, "c": CODEOWNERS, "id": pid})
    _store_waiting_pr(db, 5)
    _wait_on_ticket(db, key, PR, alice_id)
    db.close()
    return {
        "admin": admin, "ah": ah, "pid": pid, "key": key, "alice_id": alice_id,
        "alice": alice, "bob": bob, "olga": olga,
    }


def test_needs_you_lists_github_wait_with_stored_pull_request_link(client, monkeypatch):
    team = _team(client, monkeypatch)
    body = team["olga"].get(f"/api/projects/{team['pid']}/board", params={"tickets": "0"}).json()
    rows = _github_rows(body)
    assert rows == [{"kind": "github_approve", "key": team["key"], "pr_url": PR}]
    assert all(c["tickets"] == [] for c in body["columns"])


def test_needs_you_github_wait_has_a_link_for_each_pull_request_still_waiting(client, monkeypatch):
    team = _team(client, monkeypatch)
    db = open_database()
    _store_waiting_pr(db, 6)
    db.execute(
        """INSERT INTO pr_state (repo, number, head_ref, head_sha, state, merged, mergeable, author_login, reviews, checks,
                                 updated_at, mergeable_state, review_decision, requested_reviewers, files)
           VALUES (:repo, 7, 'S-1', :sha, 'open', 0, 1, 'alice', '{}', :checks, :now, 'clean', 'APPROVED', '[]', '[]')""",
        {"repo": REPO, "sha": SHA, "now": now_iso(),
         "checks": json.dumps({"total": 1, "pending": 0, "success": 1, "failure": 0})},
    )
    db.execute("UPDATE tickets SET pr_urls = :u WHERE ticket_key = :k",
               {"u": PR + "\n" + PR6 + "\nhttps://github.com/" + REPO + "/pull/7", "k": team["key"]})
    db.close()
    rows = _github_rows(team["olga"].get(f"/api/projects/{team['pid']}/board").json())
    assert {(r["key"], r["pr_url"]) for r in rows} == {(team["key"], PR), (team["key"], PR6)}


def test_needs_you_github_wait_hides_from_members_who_cannot_approve_and_from_the_author(client, monkeypatch):
    team = _team(client, monkeypatch)
    pid, key = team["pid"], team["key"]
    assert _github_rows(team["olga"].get(f"/api/projects/{pid}/board").json()) == [
        {"kind": "github_approve", "key": key, "pr_url": PR}]
    assert _github_rows(team["bob"].get(f"/api/projects/{pid}/board").json()) == []
    assert _github_rows(team["alice"].get(f"/api/projects/{pid}/board").json()) == []
    assert _github_rows(team["admin"].get(f"/api/projects/{pid}/board").json()) == []


def test_needs_you_github_wait_falls_back_to_owners_when_no_member_matches(client, monkeypatch):
    team = _team(client, monkeypatch)
    db = open_database()
    db.execute("UPDATE pr_state SET requested_reviewers = :r WHERE repo = :repo AND number = 5",
               {"r": json.dumps(["outsider"]), "repo": REPO})
    db.execute("UPDATE projects SET codeowners = :c WHERE id = :id",
               {"c": "cli/ @outsider\n", "id": team["pid"]})
    db.close()
    pid, key = team["pid"], team["key"]
    owner_rows = _github_rows(team["olga"].get(f"/api/projects/{pid}/board").json())
    assert owner_rows == [{"kind": "github_approve", "key": key, "pr_url": PR}]
    admin_rows = _github_rows(team["admin"].get(f"/api/projects/{pid}/board").json())
    assert admin_rows == [{"kind": "github_approve", "key": key, "pr_url": PR}]
    assert _github_rows(team["bob"].get(f"/api/projects/{pid}/board").json()) == []
    assert _github_rows(team["alice"].get(f"/api/projects/{pid}/board").json()) == []


def test_needs_you_github_wait_disappears_when_the_wait_clears(client, monkeypatch):
    team = _team(client, monkeypatch)
    pid = team["pid"]
    assert _github_rows(team["olga"].get(f"/api/projects/{pid}/board").json())
    db = open_database()
    db.execute("UPDATE tickets SET owner_wait_note = '' WHERE ticket_key = :k", {"k": team["key"]})
    db.execute("UPDATE pr_state SET review_decision = 'APPROVED', mergeable_state = 'clean' WHERE repo = :r AND number = 5",
               {"r": REPO})
    db.close()
    assert _github_rows(team["olga"].get(f"/api/projects/{pid}/board").json()) == []


def test_needs_you_github_wait_respects_epic_filter_and_keeps_other_kinds(client, monkeypatch):
    team = _team(client, monkeypatch)
    admin, ah, pid = team["admin"], team["ah"], team["pid"]
    epic = admin.post(f"/api/projects/{pid}/epics", json={"name": "CLI"}, headers=ah).json()["id"]
    other = admin.post(f"/api/projects/{pid}/epics", json={"name": "Docs"}, headers=ah).json()["id"]
    blocked = admin.post(f"/api/projects/{pid}/tickets", json={"summary": "Stuck", "epic": epic}, headers=ah).json()["key"]
    gated = admin.post(
        f"/api/projects/{pid}/tickets", json={"summary": "Gate", "human_approval": True, "epic": epic}, headers=ah,
    ).json()["key"]
    db = open_database()
    db.execute("UPDATE tickets SET epic = :e WHERE ticket_key = :k", {"e": epic, "k": team["key"]})
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Which DB?' WHERE ticket_key = :k", {"k": blocked})
    db.execute("UPDATE tickets SET status = 'human_approval' WHERE ticket_key = :k", {"k": gated})
    db.close()

    inside = team["olga"].get(f"/api/projects/{pid}/board", params={"epic": epic, "tickets": "0"}).json()["needs_you"]
    kinds = {(row["kind"], row["key"]) for row in inside}
    assert ("answer", blocked) in kinds
    assert ("approve", gated) in kinds
    assert ("github_approve", team["key"]) in kinds

    outside = team["olga"].get(f"/api/projects/{pid}/board", params={"epic": other, "tickets": "0"}).json()["needs_you"]
    assert all(row["key"] != team["key"] for row in outside if row["kind"] == "github_approve")
    assert all(row["key"] not in (blocked, gated) for row in outside)


def test_public_and_share_boards_omit_needs_you(client, monkeypatch):
    team = _team(client, monkeypatch)
    admin, ah, pid = team["admin"], team["ah"], team["pid"]
    assert admin.put(f"/api/projects/{pid}/public-board", json={"enabled": True}, headers=ah).status_code == 200
    share = admin.post(f"/api/projects/{pid}/share-link", headers=ah).json()["share_url"]
    code = share.rsplit("/", 1)[-1]
    anon = new_client(admin)
    public = anon.get(f"/api/public/projects/{pid}/board").json()
    shared = anon.get(f"/api/share/{code}").json()
    assert "needs_you" not in public
    assert "needs_you" not in shared
    assert set(public) == {"name", "columns"}
    assert set(shared) == {"name", "columns"}


def test_needs_you_github_link_is_built_only_from_a_stored_github_com_pull_request(client, monkeypatch):
    team = _team(client, monkeypatch)
    db = open_database()
    db.execute(
        "UPDATE tickets SET pr_urls = :u WHERE ticket_key = :k",
        {"u": "https://evil.example/github.com/acme/shop/pull/5\n"
              "https://github.com.evil.example/acme/shop/pull/5\n"
              "http://github.com/acme/shop/pull/5\n"
              "https://bitbucket.org/acme/shop/pull/5\n"
              "javascript:alert(1)\n"
              + PR,
         "k": team["key"]},
    )
    db.close()
    rows = _github_rows(team["olga"].get(f"/api/projects/{team['pid']}/board").json())
    assert rows == [{"kind": "github_approve", "key": team["key"], "pr_url": PR}]
    assert all(r["pr_url"].startswith("https://github.com/") for r in rows)


def graphql(decision: str, reviewers: list[str] | None = None):
    import httpx

    nodes = [{"requestedReviewer": {"login": name, "__typename": "User"}} for name in (reviewers or [])]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"repository": {"pullRequest": {
            "reviewDecision": decision,
            "reviewRequests": {"nodes": nodes},
        }}}})

    return handler


def blocked_pr(**extra) -> dict:
    pr = pr_obj()
    pr.update({"mergeable_state": "blocked", "requested_reviewers": [{"login": "olga"}], **extra})
    return pr


def test_approval_webhook_rereads_within_a_minute_when_github_still_waits(pg_database, monkeypatch):
    monkeypatch.delenv("JOB_LEASE_SECONDS", raising=False)
    db = open_database(pg_database)
    pid = project(db)
    people = {name: user(db, name, gid) for name, gid in (("alice", 1), ("bob", 2), ("olga", 3))}
    member(db, pid, people["olga"], "owner")
    member(db, pid, people["alice"])
    member(db, pid, people["bob"])
    db.execute("UPDATE projects SET codeowners = :c WHERE id = :id", {"c": CODEOWNERS, "id": pid})
    ticket(db, pid, "S-1", "in_review", pr_urls=PR, author_user_id=int(people["alice"]["id"]),
           ci_state="passed", ci_since="2026-12-16T09:00:00+00:00", review_epoch="2026-12-16T09:00:00+00:00")
    job = jobs.next_job(db, people["bob"], "laptop", "claude", now=at(0), kinds=["review"])
    routes = pr_routes(blocked_pr(), files=changed("cli/trun_cli/main.py"),
                       reviews=[review("bob", "APPROVED", sha=SHA)],
                       checks=[{"name": "test", "status": "completed", "conclusion": "success",
                                "html_url": "https://github.com/acme/shop/runs/1"}])
    routes["POST /graphql"] = graphql("REVIEW_REQUIRED", ["olga"])
    client, fake = app(routes)
    jobs.report_review(db, people["bob"], job["run_id"], "approved", False, lookup=client, now=at(10))
    github_sync.upsert_pr(db, REPO, blocked_pr())
    github_sync._save_json(db, REPO, 5, "checks", github_sync.summarize_checks({"test": "success"}, {}))
    db.execute("""UPDATE pr_state SET review_decision = :d, mergeable_state = 'blocked',
                  requested_reviewers = :r, files = :f, reread_soon = 0 WHERE repo = :repo AND number = 5""",
               {"d": "REVIEW_REQUIRED", "r": '["olga"]', "f": '["cli/trun_cli/main.py"]', "repo": REPO})
    jobs.sync_owner_wait(db, row(db, "S-1"), at(10))
    assert row(db, "S-1")["owner_wait_note"] != ""

    payload = {
        "action": "submitted",
        "repository": {"full_name": REPO},
        "installation": {"id": 777},
        "pull_request": {**blocked_pr(), "updated_at": "2026-12-16T10:20:00Z"},
        "review": {"id": 9, "user": {"login": "olga", "type": "User"}, "state": "approved",
                   "submitted_at": "2026-12-16T10:20:00Z", "commit_id": SHA, "body": "ok",
                   "html_url": "https://github.com/acme/shop/pull/5#pullrequestreview-9",
                   "author_association": "OWNER"},
    }
    github_sync.handle_event(db, "pull_request_review", payload, client)
    stored = github_sync.pr_state_row(db, REPO, 5)
    assert stored["review_decision"] == "REVIEW_REQUIRED"
    assert int(stored.get("reread_soon") or 0) == 1
    jobs.sync_owner_wait(db, row(db, "S-1"), at(20))
    assert row(db, "S-1")["owner_wait_note"] != ""

    # Fresh updated_at would skip the regular 5-minute poll; the approval asks for a sooner read.
    reads_before = sum(1 for path in fake.paths() if path.endswith("/pulls/5") or path.endswith("/graphql"))
    assert github_sync.poll_github(db, client) != ""
    reads_after = sum(1 for path in fake.paths() if "/pulls/5" in path or path.endswith("/graphql"))
    assert reads_after > reads_before
    stored = github_sync.pr_state_row(db, REPO, 5)
    assert int(stored.get("reread_soon") or 0) == 0

    # GitHub has caught up: the next webhook/poll path can clear the wait. A fresh row is not read again.
    routes["POST /graphql"] = graphql("APPROVED", [])
    fake.routes["POST /graphql"] = graphql("APPROVED", [])
    fake.routes[f"GET /repos/{REPO}/pulls/5"] = {**pr_obj(mergeable=True), "mergeable_state": "clean",
                                                 "requested_reviewers": []}
    db.execute("UPDATE pr_state SET updated_at = :n, reread_soon = 0 WHERE repo = :r AND number = 5",
               {"n": now_iso(), "r": REPO})
    assert github_sync.poll_github(db, client) == ""
    db.close()
