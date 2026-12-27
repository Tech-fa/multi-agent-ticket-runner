"""End to end, in one process, with no network:

- the real backend app (a temp database, GitHub as a FakeGitHub behind the App client), served to trun's client
  through Starlette's in-process transport (every request is recorded);
- a bare git repository as the GitHub remote (TRUN_GIT_URL_TEMPLATE), a fake `gh` on PATH, a fake `claude`
  that prints stream-json, commits, opens the pull request and runs `trun report …` (a real subprocess, which
  reaches the running `trun work` through the workspace relay);
- alice implements S-1, bob reviews and approves it (CI green but not merged), then olga's trun gets the merge
  job and merges it with `gh pr merge`.

The job's GitHub token must never appear in any request to the server, although the fake agent prints it
into its chat. The trun token and a secret job environment value must not appear in request bodies either.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx
import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND / "tests"))
pytest.importorskip("ticket_runner", reason="the backend package is needed for the end-to-end test")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from _api_fixtures import client, env, login_as, new_client, sign_in  # noqa: E402,F401
from _github_fixtures import JOB_TOKEN, app_env, repo_routes  # noqa: E402,F401
from _jobs_fixtures import REPO, SHA, changed, check, member, pr_obj, pr_routes, review, user  # noqa: E402
from helpers import GH_TOKEN, YML, approve_yml, bare_repo, fake_agent, fake_gh, trun_shim  # noqa: E402
from trun_cli import client as trun_client  # noqa: E402
from trun_cli import config  # noqa: E402
from trun_cli.main import app as trun_app  # noqa: E402

SERVER = "https://trun.test"
CHECKOUT = BACKEND.parent

AGENT = """\
mode = "review" if prompt.startswith("# Review") else "implement"
with open(os.environ["FAKE_TRACE"], "a") as fh:
    fh.write(json.dumps({"mode": mode, "cwd": os.getcwd(), "tmpdir": os.environ["TMPDIR"]}) + "\\n")
emit({"type": "system", "subtype": "init", "model": "claude-test"})
emit(usage(1000, 50, mode + "-1"))
token = os.environ.get("GH_TOKEN") or ""
cfg = os.environ.get("GH_CONFIG_DIR") or ""
if cfg:
    for line in open(os.path.join(cfg, "hosts.yml"), encoding="utf-8"):
        if "oauth_token:" in line:
            token = line.split(":", 1)[1].strip()
emit("token check " + token)
trun_home = os.environ.get("TRUN_HOME") or ""
trun_token = ""
cred = os.path.join(trun_home, "credentials")
if os.path.isfile(cred):
    data = json.loads(open(cred, encoding="utf-8").read())
    trun_token = next(iter(data.values()), "") if isinstance(data, dict) else ""
emit("trun token " + trun_token)
emit("env secret " + (os.environ.get("SHOP_API_TOKEN") or ""))
time.sleep(1.5)  # long enough for a heartbeat or two
if mode == "implement":
    with open("cart.txt", "a") as fh:
        fh.write("empty cart message\\n")
    sh("git", "add", "-A")
    sh("git", "commit", "-q", "-m", "S-1: empty cart message")
    sh("git", "push", "-q", "-u", "origin", "S-1")
    url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
    emit(usage(1200, 80, mode + "-2"))
    sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
else:
    assert "empty cart message" in open("cart.txt").read(), "the review clone is not at the pull request's head"
    if "comment review" in prompt or "--comment" in prompt:
        sh("gh", "pr", "review", "5", "--comment", "--body", "Approved: checked the empty cart.")
        emit(usage(800, 40, mode + "-2"))
        sh("trun", "report", "review", "--commented-approve")
    else:
        sh("gh", "pr", "review", "5", "--approve", "--body", "Checked the empty cart.")
        emit(usage(800, 40, mode + "-2"))
        sh("trun", "report", "review", "--approved")
emit({"type": "result", "result": "finished " + mode, "total_cost_usd": 0.12,
      "modelUsage": {"claude-test": {"inputTokens": 2200, "outputTokens": 130, "cacheReadInputTokens": 7,
                                     "cacheCreationInputTokens": 3}}})
"""


@pytest.fixture
def world(client, app_env, tmp_path, monkeypatch):  # noqa: F811
    from ticket_runner.db import fetch_all, open_database
    from ticket_runner.services.tokens import create_token

    root = Path(os.environ["TICKET_RUNNER_ROOT"])
    for name in ("docs", "templates"):
        if (CHECKOUT / name).exists() and not (root / name).exists():
            os.symlink(CHECKOUT / name, root / name)
    (root / "data" / "agents").mkdir(parents=True, exist_ok=True)

    # GitHub, as the server's App sees it. The pull request's state follows what the fake gh was asked to do.
    gh_log = tmp_path / "gh.log"
    gh_log.touch()

    def gh_did(*words: str) -> bool:
        return any(json.loads(line)["args"][:len(words)] == list(words) for line in gh_log.read_text().splitlines())

    app_env.routes.update(repo_routes(REPO, {"ticket-runner.yml": YML, "AGENTS.md": "# Shop\n",
                                            "docs/knowledge/README.md": "# Now\n"}))
    app_env.routes.update(pr_routes(pr_obj(ref="S-1"), files=changed("cart.txt"), checks=[check("ci/test", "success")]))
    app_env.routes[f"GET /repos/{REPO}/pulls/5"] = lambda r: httpx.Response(
        200, json=pr_obj(ref="S-1", state="closed", merged=True) if gh_did("pr", "merge") else pr_obj(ref="S-1"))
    def reviews_now(_request):
        if not gh_did("pr", "review"):
            return httpx.Response(200, json=[])
        if gh_did("pr", "review", "5", "--comment"):
            return httpx.Response(200, json=[review("ticket-runner-test[bot]", "COMMENTED",
                                                    when="2099-01-01T00:00:00Z", body="Approved: checked.")])
        return httpx.Response(200, json=[review("bob", "APPROVED", when="2099-01-01T00:00:00Z")])

    app_env.routes[f"GET /repos/{REPO}/pulls/5/reviews"] = reviews_now

    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["project"]["id"]
    assert client.post(f"/api/projects/{pid}/start", headers=h).status_code == 200
    db = open_database()
    tokens = {}
    try:
        for login, gid in (("alice", 1), ("bob", 2), ("olga", 3)):
            u = user(db, login, gid)
            _, tokens[login] = create_token(db, int(u["id"]), login + "-laptop")
            member(db, pid, u, "owner" if login == "olga" else "member")
    finally:
        db.close()
    r = client.post(f"/api/projects/{pid}/tickets", json={"summary": "Empty cart message", "description": "Show it."}, headers=h)
    assert r.status_code == 201 and r.json()["key"] == "S-1", r.text

    # This machine: the remote, gh, the agent, trun on PATH, and the server served in-process.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes)
    fake_gh(bin_dir, gh_log)
    trun_shim(bin_dir)
    fake_agent(bin_dir, "claude", AGENT)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("FAKE_TRACE", str(tmp_path / "trace.jsonl"))
    monkeypatch.setenv("SHOP_API_TOKEN", "shop-env-secret-value-99")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"), ("GIT_COMMITTER_NAME", "t"),
                 ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)

    requests: list[dict] = []

    def record(request: httpx.Request) -> None:
        requests.append({"method": request.method, "url": str(request.url), "headers": dict(request.headers),
                         "body": request.content.decode("utf-8", "replace")})

    def factory(server: str) -> httpx.Client:
        c = TestClient(client.app, base_url=server)
        c.event_hooks = {"request": [record], "response": []}
        return c

    monkeypatch.setattr(trun_client, "HTTP_FACTORY", factory)
    config.update(server=SERVER, agent="claude", heartbeat_seconds=0.5, log_seconds=0.3, accepted_unattended=True,
                  env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                            "FAKE_TRACE", "SHOP_API_TOKEN"])
    approve_yml(SERVER, pid, YML)

    def run_rows():
        conn = open_database()
        try:
            return fetch_all(conn, "SELECT * FROM job_runs ORDER BY started_at, seq")
        finally:
            conn.close()

    def ticket_row():
        conn = open_database()
        try:
            return fetch_all(conn, "SELECT * FROM tickets WHERE ticket_key = 'S-1'")[0]
        finally:
            conn.close()

    return {"pid": pid, "tokens": tokens, "requests": requests, "gh_log": gh_log, "tmp": tmp_path, "client": client,
            "runs": run_rows, "ticket": ticket_row, "monkeypatch": monkeypatch}


def trun_as(world, login: str, *args: str):
    world["monkeypatch"].setenv("TRUN_TOKEN", world["tokens"][login])
    config.store_token(SERVER, world["tokens"][login])
    result = CliRunner().invoke(trun_app, list(args), catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return result.output


def test_implement_review_and_merge_end_to_end(world):
    # 1. alice's trun implements S-1.
    out = trun_as(world, "alice", "work", "--once")
    assert "[S-1] implement job" in out and "reported done" in out, out
    t = world["ticket"]()
    assert t["status"] == "in_review" and t["ci_state"] == "passed" and t["pr_urls"] == f"https://github.com/{REPO}/pull/5"
    implement = world["runs"]()[0]
    assert implement["kind"] == "implement" and implement["outcome"] == "done" and implement["machine"]
    assert (implement["input_tokens"], implement["output_tokens"], implement["cache_read_tokens"],
            implement["cache_write_tokens"]) == (2200, 130, 7, 3)  # the final totals, sent after the agent exited
    assert implement["usage_source"] == "measured" and implement["model"] == "claude-test" and implement["cost_usd"] == 0.12
    trace = [json.loads(x) for x in (world["tmp"] / "trace.jsonl").read_text().splitlines()]
    work = config.work_dir().resolve()
    assert Path(trace[0]["cwd"]).resolve().parent.parent == work and Path(trace[0]["cwd"]).name == "repo"
    assert Path(trace[0]["tmpdir"]).name == "tmp"
    assert not list(config.work_dir().iterdir())  # the workspace was removed
    assert config.runs() == {}

    chat = world["client"].get("/api/tickets/S-1/log", headers={"Authorization": "Bearer " + world["tokens"]["alice"]}).json()
    texts = [e["text"] for e in chat["entries"]]
    assert "step implement-1" in texts and "finished implement" in texts
    assert any("token check [redacted]" in x for x in texts)
    assert any("trun token [redacted]" in x for x in texts)
    assert any("env secret [redacted]" in x for x in texts)

    paths = [r["method"] + " " + httpx.URL(r["url"]).path for r in world["requests"]]
    assert "POST /api/jobs/next" in paths and any(p.endswith("/heartbeat") for p in paths)
    assert any(p.endswith("/log") for p in paths) and any(p.endswith("/report") for p in paths)

    # 2. bob's trun reviews it and approves; CI is green but it is not merged yet.
    out = trun_as(world, "bob", "work", "--once")
    assert "[S-1] review job" in out and "reported review" in out, out
    t = world["ticket"]()
    assert t["status"] == "in_review" and t["approved_head_sha"] == SHA and t["reviewer_user_id"] is None
    review_run = world["runs"]()[1]
    assert review_run["kind"] == "review" and review_run["outcome"] == "approved" and review_run["input_tokens"] == 2200

    # 3. olga's trun gets the merge job first and merges it with gh, with no agent.
    out = trun_as(world, "olga", "work", "--once")
    assert "merge job" in out and "merged" in out, out
    t = world["ticket"]()
    assert t["status"] == "done" and t["approved_head_sha"] == ""
    merge_run = world["runs"]()[2]
    assert merge_run["kind"] == "merge" and merge_run["outcome"] == "merged"

    gh_calls = [json.loads(x) for x in world["gh_log"].read_text().splitlines()]
    merge = [c for c in gh_calls if c["args"][:2] == ["pr", "merge"]]
    assert merge and merge[0]["args"] == ["pr", "merge", f"https://github.com/{REPO}/pull/5", "--squash", "--match-head-commit", SHA]
    assert not any(c["args"][:2] == ["auth", "token"] for c in gh_calls)
    assert all(c.get("gh_config_dir") and JOB_TOKEN in (c.get("hosts") or "") for c in gh_calls if c["args"][:2] != ["auth", "status"])
    assert all(not c["gh_token"] for c in gh_calls)

    # Nothing sent to the server ever held the GitHub token. The trun token and a secret
    # environment value must not appear in URLs or bodies (the trun token is the Authorization header).
    assert world["requests"]
    env_secret = "shop-env-secret-value-99"
    trun_tokens = list(world["tokens"].values())
    for r in world["requests"]:
        blob = r["url"] + r["body"] + json.dumps(r["headers"])
        assert GH_TOKEN not in blob and JOB_TOKEN not in blob, r
        body_blob = r["url"] + r["body"]
        assert env_secret not in body_blob, r
        assert not any(token and token in body_blob for token in trun_tokens), r


def test_login_next_heartbeat_report_and_propose(world, monkeypatch, tmp_path):
    from trun_cli import main

    # trun login: the device flow against the real server; alice approves the code in her browser.
    browser = new_client(world["client"])
    h = login_as(browser, monkeypatch, "alice", 1)
    started = {}
    original = trun_client.Api.device_start

    def device_start(self, machine):
        started.update(original(self, machine))
        return started

    def approve(_seconds):
        if not started.get("approved"):
            r = browser.post("/api/device/approve", json={"user_code": started["user_code"]}, headers=h)
            assert r.status_code == 200, r.text
            started["approved"] = True

    monkeypatch.setattr(trun_client.Api, "device_start", device_start)
    monkeypatch.setattr(main, "_sleep", approve)
    monkeypatch.setattr(main.webbrowser, "open", lambda url: True)
    monkeypatch.delenv("TRUN_TOKEN", raising=False)
    result = CliRunner().invoke(trun_app, ["login", SERVER, "--machine", "alice-mbp"], catch_exceptions=False)
    assert result.exit_code == 0 and "Signed in to https://trun.test as alice" in result.output, result.output
    assert config.file_mode(config.credentials_path()) == 0o600  # no keychain in tests: the 0600 file
    token = config.read_token(SERVER)
    assert token.startswith("tr_") and config.load()["token_id"]

    # trun next: the workspace is prepared, the brief printed, the run remembered; no agent starts.
    result = CliRunner().invoke(trun_app, ["next"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "# Ticket S-1: Empty cart message" in result.output and "trun heartbeat S-1" in result.output
    assert "GH_CONFIG_DIR" in result.output and "short-lived token" in result.output
    assert "export GH_CONFIG_DIR=" in result.output
    assert "at least every 30 minutes" in result.output  # interactive: the longer lease (trun work gets 5)
    (run_id, entry), = config.runs().items()
    assert entry["mode"] == "interactive" and entry["key"] == "S-1"
    assert float(entry.get("github_token_expires") or 0) > 0
    info = json.loads((Path(entry["workspace"]) / "trun.json").read_text())
    assert float(info.get("github_token_expires") or 0) > 0
    repo = Path(entry["workspace"]) / "repo"
    assert (repo / "cart.txt").is_file() and (Path(entry["workspace"]) / "setup.txt").is_file()
    assert str(repo) in (Path(entry["workspace"]) / "brief.md").read_text()  # <clone> replaced

    token_calls = [r for r in world["requests"] if r["url"].endswith("/github-token")]
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(trun_app, ["heartbeat", "S-1"], catch_exceptions=False)
    assert result.exit_code == 0 and "Lease extended" in result.output, result.output
    # The first token still has most of the hour left: heartbeat from the workspace must not ask for another.
    assert [r for r in world["requests"] if r["url"].endswith("/github-token")] == token_calls
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(trun_app, ["status"], catch_exceptions=False)
    assert "S-1  implement  (interactive)" in result.output, result.output

    # The person's own agent proposes a follow-up from inside the workspace: alice is a member, so it is a proposal.
    monkeypatch.chdir(repo)
    body = tmp_path / "bug.md"
    body.write_text("The cart total is wrong when empty.")
    result = CliRunner().invoke(trun_app, ["propose", "ticket", "--title", "Cart total bug", "--body-file", str(body),
                                           "--bug-of", "S-1", "--reason", "Found while testing"], catch_exceptions=False)
    assert result.exit_code == 0 and "Sent to the project owners as proposal #" in result.output, result.output

    # ...works in the clone, opens the pull request, and reports with self-reported usage.
    import subprocess

    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "S-1"], check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "S-1"], check=True)
    result = CliRunner().invoke(trun_app, ["report", "done", "--pr", f"https://github.com/{REPO}/pull/5", "--test-cmd",
                                           "npm test", "--usage-input", "500", "--usage-output", "50"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "S-1 is in review" in result.output and "stays because you are in it" in result.output
    row = world["runs"]()[0]
    assert row["outcome"] == "done" and (row["input_tokens"], row["output_tokens"], row["usage_source"]) == (500, 50, "self_reported")
    assert config.runs() == {}
    monkeypatch.chdir(tmp_path)

    # In a shared project an owner's token write is a proposal; an owner approves it in the browser.
    # An edit still merges over the current form.
    monkeypatch.setenv("TRUN_TOKEN", world["tokens"]["olga"])
    result = CliRunner().invoke(trun_app, ["propose", "ticket", "--title", "Owner ticket", "--project", str(world["pid"])],
                                catch_exceptions=False)
    assert result.exit_code == 0 and "Sent to the project owners as proposal #" in result.output, result.output
    proposal_id = int(result.output.split("proposal #")[1].split(":")[0])
    csrf = {"X-CSRF-Token": world["client"].get("/api/session").json()["csrf"]}
    approved = world["client"].post(f"/api/proposals/{proposal_id}/approve", json={}, headers=csrf)
    assert approved.status_code == 200, approved.text
    new_key = approved.json()["proposal"]["result"]["key"]
    result = CliRunner().invoke(trun_app, ["propose", "edit", new_key, "--priority", "must", "--description-file", str(body)],
                                catch_exceptions=False)
    assert result.exit_code == 0 and "Sent to the project owners as proposal #" in result.output, result.output
    edit_id = int(result.output.split("proposal #")[1].split(":")[0])
    approved = world["client"].post(f"/api/proposals/{edit_id}/approve", json={}, headers=csrf)
    assert approved.status_code == 200, approved.text
    t = world["client"].get(f"/api/tickets/{new_key}", headers={"Authorization": "Bearer " + world["tokens"]["olga"]}).json()
    assert t["input"]["summary"] == "Owner ticket" and t["input"]["priority"] == "must"
    assert t["input"]["description"] == "The cart total is wrong when empty."
    result = CliRunner().invoke(trun_app, ["propose", "edit", new_key, "--nonsense", "x"], catch_exceptions=False)
    assert result.exit_code == 1 and "Unknown field" in result.output
