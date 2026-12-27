"""POST /api/github/webhook: signature, dedupe, installation, push, and the pr_state cache. Plus the polling
fallback. Payloads are trimmed recordings of GitHub's shapes."""

from __future__ import annotations

import itertools
import json

import pytest

from _api_fixtures import client, env, sign_in  # noqa: F401
from _github_fixtures import INSTALLATION, FakeGitHub, app_env, contents, make_client, repo_routes, signed  # noqa: F401
from ticket_runner.db import memory_db, open_database
from ticket_runner.services import github_app, github_sync

REPO = {"id": 1, "name": "shop", "full_name": "acme/shop", "owner": {"login": "acme"}}
INST = {"id": INSTALLATION, "account": {"login": "acme"}}
SHA = "a" * 40
_deliveries = itertools.count(1)


def post(client, event: str, payload: dict | bytes, delivery: str = "", signature: str | None = None):
    raw, sig = signed(payload)
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery or f"d-{next(_deliveries)}",
               "Content-Type": "application/json"}
    if signature != "":
        headers["X-Hub-Signature-256"] = sig if signature is None else signature
    return client.post("/api/github/webhook", content=raw, headers=headers)


def pr_payload(action="opened", number=5, sha=SHA, state="open", merged=False, mergeable=None) -> dict:
    return {"action": action, "number": number, "repository": REPO, "installation": {"id": INSTALLATION},
            "pull_request": {"number": number, "state": state, "merged": merged, "mergeable": mergeable,
                             "html_url": f"https://github.com/acme/shop/pull/{number}",
                             "head": {"ref": "S-1", "sha": sha}, "base": {"ref": "main"}, "user": {"login": "alice"}}}


@pytest.fixture
def shop(client, app_env):
    """A project on acme/shop with the App installed."""
    app_env.routes.update(repo_routes("acme/shop", {"ticket-runner.yml": "test: npm test\n", "AGENTS.md": "# A\n",
                                                   "docs/knowledge/README.md": "# Now\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": "acme/shop"}, headers=h)
    assert r.status_code == 201, r.text
    return {"pid": r.json()["project"]["id"], "h": h, "fake": app_env}


def _db():
    return open_database()


def _project(pid: int) -> dict:
    db = _db()
    try:
        return db.execute("SELECT * FROM projects WHERE id = :id", {"id": pid}).fetchone()
    finally:
        db.close()


def test_signature_is_required(client, app_env):
    assert post(client, "ping", {"zen": "hi"}, signature="").status_code == 401
    assert post(client, "ping", {"zen": "hi"}, signature="sha256=" + "0" * 64).status_code == 401
    assert post(client, "ping", {"zen": "hi"}, signature="sha1=abc").status_code == 401
    r = post(client, "ping", {"zen": "hi"})
    assert r.status_code == 200 and r.json() == {"ok": True, "result": "ignored"}


def test_webhook_without_secret_is_refused(client, monkeypatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    assert post(client, "ping", {}).status_code == 503


def test_duplicate_delivery_is_ignored(client, app_env, monkeypatch):
    seen = []
    monkeypatch.setattr(github_sync, "handle_event", lambda db, e, p, c: seen.append(e) or "handled")
    assert post(client, "push", {"ref": "x"}, delivery="same").json()["result"] == "handled"
    assert post(client, "push", {"ref": "x"}, delivery="same").json() == {"ok": True, "duplicate": True}
    assert seen == ["push"]


def test_failed_delivery_can_be_redelivered(client, app_env, monkeypatch):
    def boom(db, e, p, c):
        raise RuntimeError("database is busy")

    monkeypatch.setattr(github_sync, "handle_event", boom)
    assert post(client, "push", {}, delivery="retry-me").status_code == 500
    monkeypatch.setattr(github_sync, "handle_event", lambda db, e, p, c: "ok now")
    assert post(client, "push", {}, delivery="retry-me").json()["result"] == "ok now"


def test_old_deliveries_are_pruned():
    db = memory_db()
    db.execute("INSERT INTO github_deliveries (delivery_id, event, received_at) VALUES ('old', 'push', '2000-01-01T00:00:00+00:00')")
    assert github_sync.record_delivery(db, "new", "push") is True
    assert [r["delivery_id"] for r in db.execute("SELECT delivery_id FROM github_deliveries").fetchall()] == ["new"]


def test_installation_events_set_and_clear(client, shop):
    pid = shop["pid"]
    db = _db()
    db.execute("UPDATE projects SET installation_id = NULL WHERE id = :id", {"id": pid})
    db.close()
    post(client, "installation", {"action": "created", "installation": INST,
                                  "repositories": [{"full_name": "Acme/Shop"}, {"full_name": "acme/other"}]})
    assert _project(pid)["installation_id"] == INSTALLATION
    post(client, "installation", {"action": "deleted", "installation": INST})
    assert _project(pid)["installation_id"] is None
    post(client, "installation_repositories", {"action": "added", "installation": INST,
                                               "repositories_added": [{"full_name": "acme/shop"}], "repositories_removed": []})
    assert _project(pid)["installation_id"] == INSTALLATION
    post(client, "installation_repositories", {"action": "removed", "installation": INST,
                                               "repositories_added": [], "repositories_removed": [{"full_name": "acme/shop"}]})
    assert _project(pid)["installation_id"] is None
    # An installation on every repository of the account.
    post(client, "installation", {"action": "created", "installation": {**INST, "repository_selection": "all"}})
    assert _project(pid)["installation_id"] == INSTALLATION
    post(client, "installation", {"action": "suspend", "installation": INST})
    assert _project(pid)["installation_id"] is None


def test_push_to_base_marks_config_for_the_worker(client, shop):
    pid, fake = shop["pid"], shop["fake"]
    assert json.loads(_project(pid)["config_json"])["test"] == "npm test"
    fake.routes["GET /repos/acme/shop/contents/ticket-runner.yml"] = contents("ticket-runner.yml", "test: make check\n", "v2")
    r = post(client, "push", {"ref": "refs/heads/feature", "repository": REPO, "installation": {"id": INSTALLATION}})
    assert r.json()["result"] == "push feature: marked 0 for refresh"
    assert json.loads(_project(pid)["config_json"])["test"] == "npm test"
    r = post(client, "push", {"ref": "refs/heads/main", "repository": REPO, "installation": {"id": INSTALLATION}})
    assert r.json()["result"] == "push main: marked 1 for refresh"
    assert _project(pid)["config_checked_at"] == "", "the push only marks the config stale"
    assert json.loads(_project(pid)["config_json"])["test"] == "npm test", "nothing is read inside the webhook"
    db = _db()
    try:
        github_sync.poll_github(db, github_app.app_client())
    finally:
        db.close()
    row = _project(pid)
    assert json.loads(row["config_json"])["test"] == "make check" and row["config_sha"] == "v2"


@pytest.fixture
def hook_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(github_sync, "on_pr_state_changed", lambda db, row: calls.append(dict(row)))
    return calls


def _pr(number=5) -> dict:
    db = _db()
    try:
        return github_sync.pr_state_row(db, "acme/shop", number)
    finally:
        db.close()


def test_pull_request_events_upsert_pr_state(client, shop, hook_calls):
    assert post(client, "pull_request", pr_payload()).status_code == 200
    row = _pr()
    assert (row["head_ref"], row["head_sha"], row["state"], row["merged"], row["mergeable"], row["author_login"]) == (
        "S-1", SHA, "open", 0, None, "alice")
    assert row["checks"]["total"] == 0 and row["reviews"]["approved"] == []
    assert len(hook_calls) == 1 and hook_calls[0]["number"] == 5

    # Reviews: latest decisive review per reviewer; a comment does not undo an approval.
    review = {**pr_payload("submitted"), "review": {"user": {"login": "bob"}, "state": "changes_requested",
                                                    "submitted_at": "2026-12-16T10:00:00Z", "commit_id": SHA}}
    post(client, "pull_request_review", review)
    assert _pr()["reviews"]["changes_requested"] == ["bob"]
    review["review"] = {**review["review"], "state": "approved"}
    post(client, "pull_request_review", review)
    review["review"] = {**review["review"], "state": "commented"}
    post(client, "pull_request_review", review)
    reviews = _pr()["reviews"]
    assert reviews["approved"] == ["bob"] and reviews["changes_requested"] == [] and reviews["by_user"]["bob"]["state"] == "APPROVED"
    post(client, "pull_request_review", {**review, "action": "dismissed", "review": {**review["review"], "state": "approved"}})
    assert _pr()["reviews"]["approved"] == []

    # Checks: one row per check name, summarised.
    def run(name, status, conclusion=None):
        return {"action": "completed", "repository": REPO, "installation": {"id": INSTALLATION},
                "check_run": {"name": name, "head_sha": SHA, "status": status, "conclusion": conclusion,
                              "pull_requests": [{"number": 5, "head": {"ref": "S-1", "sha": SHA}}]}}

    post(client, "check_run", run("lint", "completed", "success"))
    post(client, "check_run", run("test", "in_progress"))
    post(client, "status", {"sha": SHA, "context": "ci/legacy", "state": "error", "repository": REPO})
    checks = _pr()["checks"]
    assert {k: checks[k] for k in ("total", "pending", "success", "failure", "names_failed")} == {
        "total": 3, "pending": 1, "success": 1, "failure": 1, "names_failed": ["ci/legacy"]}
    post(client, "check_run", run("test", "completed", "failure"))
    assert _pr()["checks"]["names_failed"] == ["ci/legacy", "test"]
    # Checks of another commit are ignored.
    other = run("test", "completed", "success")
    other["check_run"]["head_sha"] = "b" * 40
    post(client, "check_run", other)
    assert _pr()["checks"]["failure"] == 2

    # A new head commit starts with no checks; merging is recorded.
    post(client, "pull_request", pr_payload("synchronize", sha="c" * 40, mergeable=True))
    row = _pr()
    assert row["head_sha"] == "c" * 40 and row["checks"]["total"] == 0 and row["mergeable"] == 1
    assert row["reviews"]["by_user"]["bob"]["state"] == "DISMISSED"
    post(client, "pull_request", pr_payload("closed", sha="c" * 40, state="closed", merged=True))
    assert _pr()["merged"] == 1 and _pr()["state"] == "closed"
    assert len(hook_calls) == 11


def test_check_suite_rereads_checks_through_the_app(client, shop, hook_calls):
    fake = shop["fake"]
    post(client, "pull_request", pr_payload())
    fake.routes[f"GET /repos/acme/shop/commits/{SHA}/check-runs"] = {"total_count": 2, "check_runs": [
        {"name": "build", "status": "completed", "conclusion": "success"},
        {"name": "e2e", "status": "completed", "conclusion": "timed_out"}]}
    fake.routes[f"GET /repos/acme/shop/commits/{SHA}/status"] = {"state": "success", "statuses": []}
    post(client, "check_suite", {"action": "completed", "repository": REPO, "installation": {"id": INSTALLATION},
                                 "check_suite": {"head_sha": SHA, "status": "completed", "conclusion": "failure",
                                                 "pull_requests": [{"number": 5}]}})
    checks = _pr()["checks"]
    assert checks["total"] == 2 and checks["names_failed"] == ["e2e"] and len(hook_calls) == 2


def test_events_for_unknown_repos_are_ignored(client, shop, hook_calls):
    other = pr_payload()
    other["repository"] = {**REPO, "full_name": "someone/else"}
    assert post(client, "pull_request", other).json()["result"] == "ignored"
    assert hook_calls == []


# --- polling --------------------------------------------------------------------------------------------

def test_poll_github_refreshes_stale_configs_and_tracked_prs(hook_calls):
    db = memory_db()
    db.execute("""INSERT INTO projects (name, base_branch, key_prefix, created_at, updated_at, github_repo, installation_id)
                  VALUES ('Shop', 'main', 'S', 'now', 'now', 'acme/shop', :i)""", {"i": INSTALLATION})
    pid = db.execute("SELECT id FROM projects").fetchone()["id"]
    now = "2026-12-16T00:00:00+00:00"
    for key, status, url in (("S-1", "in_review", "https://github.com/acme/shop/pull/5"),
                             ("S-2", "done", "https://github.com/acme/shop/pull/6"),
                             ("S-3", "in_review", "https://github.com/other/repo/pull/7")):
        db.execute("""INSERT INTO tickets (ticket_key, status, pr_urls, created_at, updated_at, project_id)
                      VALUES (:k, :s, :u, :now, :now, :p)""", {"k": key, "s": status, "u": url, "now": now, "p": pid})
    routes = repo_routes("acme/shop", {"ticket-runner.yml": "test: npm test\n"})
    routes.update({
        "GET /repos/acme/shop/pulls/5": pr_payload()["pull_request"],
        "GET /repos/acme/shop/pulls/5/reviews": [{"user": {"login": "bob"}, "state": "APPROVED", "commit_id": SHA}],
        f"GET /repos/acme/shop/commits/{SHA}/check-runs": {"total_count": 1, "check_runs": [
            {"name": "ci", "status": "completed", "conclusion": "success"}]},
        f"GET /repos/acme/shop/commits/{SHA}/status": {"state": "pending", "statuses": []},
    })
    fake = FakeGitHub(routes)
    app = make_client(fake)
    assert github_sync.poll_github(db, None) == ""
    line = github_sync.poll_github(db, app)
    assert line == "github: 1 config(s), 1 pull request(s)"
    row = github_sync.pr_state_row(db, "acme/shop", 5)
    assert row["reviews"]["approved"] == ["bob"] and row["checks"]["success"] == 1 and len(hook_calls) == 1
    assert not any("/pulls/6" in p or "other/repo" in p for p in fake.paths())
    # Fresh now: nothing to do on the next tick.
    assert github_sync.poll_github(db, app) == ""


def test_worker_tick_skips_github_without_app(monkeypatch):
    from ticket_runner.worker import tick_github_step

    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    assert tick_github_step(memory_db()) == ""
