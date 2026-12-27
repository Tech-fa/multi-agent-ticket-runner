"""The GitHub App client (JWT, installation tokens, read helpers), the project GitHub API, export, and
backfill-repos. GitHub is a MockTransport; nothing reaches the network."""

from __future__ import annotations

import io
import subprocess
import zipfile

import httpx
import jwt
import pytest

from _api_fixtures import client, env, join_and_approve, login_as, make_project, new_client, sign_in  # noqa: F401
from _github_fixtures import (  # noqa: F401
    API,
    APP_ID,
    INSTALLATION,
    SLUG,
    TOKEN,
    FakeGitHub,
    app_env,
    app_key,
    contents,
    make_client,
    repo_routes,
)
from ticket_runner.services.github_app import GitHubAppError, clean_github_repo

OWNER_ONLY = "Only a project owner can do this."


# --- auth -------------------------------------------------------------------------------------------------

def test_app_jwt_is_rs256_with_the_right_claims():
    fake = FakeGitHub()
    app = make_client(fake, clock=lambda: 1_700_000_000)
    token = app.app_jwt()
    assert jwt.get_unverified_header(token)["alg"] == "RS256"
    claims = jwt.decode(token, app_key()[1], algorithms=["RS256"], options={"verify_exp": False, "verify_iat": False})
    assert claims == {"iss": APP_ID, "iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540}
    assert "PRIVATE" not in repr(app)


def test_bad_private_key_gives_a_clean_error():
    from ticket_runner.services.github_app import GitHubApp

    app = GitHubApp(APP_ID, "-----BEGIN PRIVATE KEY-----\nnope\n-----END PRIVATE KEY-----", API)
    with pytest.raises(GitHubAppError) as e:
        app.app_jwt()
    assert "nope" not in str(e.value) and "GITHUB_APP_PRIVATE_KEY" in str(e.value)


def test_installation_token_is_cached_then_refreshed():
    now = [1_000_000.0]
    issued = []

    def issue(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("Bearer ")
        issued.append(1)
        from datetime import datetime, timezone

        expires = datetime.fromtimestamp(now[0] + 3600, timezone.utc).isoformat().replace("+00:00", "Z")
        return httpx.Response(201, json={"token": f"ghs_t{len(issued)}", "expires_at": expires})

    fake = FakeGitHub({f"POST /app/installations/{INSTALLATION}/access_tokens": issue,
                       "GET /repos/acme/shop": {"full_name": "acme/shop", "default_branch": "main"}})
    app = make_client(fake, clock=lambda: now[0])
    assert app.installation_token(INSTALLATION) == "ghs_t1"
    app.repo_info(INSTALLATION, "acme", "shop")
    assert fake.requests[-1].headers["authorization"] == "token ghs_t1"
    now[0] += 3000  # 10 minutes left: still cached
    assert app.installation_token(INSTALLATION) == "ghs_t1" and len(issued) == 1
    now[0] += 400  # under 5 minutes left: renewed
    assert app.installation_token(INSTALLATION) == "ghs_t2" and len(issued) == 2
    # Another client in the same process reuses the cached token.
    from ticket_runner.services.github_app import GitHubApp

    other = GitHubApp(APP_ID, app_key()[0], API, transport=fake.transport(), clock=lambda: now[0])
    assert other.installation_token(INSTALLATION) == "ghs_t2" and len(issued) == 2


def test_job_installation_token_is_scoped_and_not_cached():
    import json

    from _github_fixtures import JOB_TOKEN, WRITE_PERMISSIONS
    from ticket_runner.services.github_app import JOB_TOKEN_PERMISSIONS

    fake = FakeGitHub()
    app = make_client(fake)
    first = app.job_installation_token(INSTALLATION, "shop")
    second = app.job_installation_token(INSTALLATION, "shop")
    assert first["token"] == JOB_TOKEN and second["token"] == JOB_TOKEN
    posts = [r for r in fake.requests if r.method == "POST" and r.url.path.endswith("/access_tokens")]
    assert len(posts) == 2  # not cached with the read-only installation token
    body = json.loads(posts[0].content)
    assert body == {"repositories": ["shop"], "permissions": JOB_TOKEN_PERMISSIONS}
    assert first["permissions"] == WRITE_PERMISSIONS
    # The read-only cache is a different token.
    assert app.installation_token(INSTALLATION) != JOB_TOKEN


def test_app_settings_from_env(monkeypatch, tmp_path):
    from ticket_runner.services import github_app

    for name in ("GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GITHUB_APP_PRIVATE_KEY_PATH", "GITHUB_APP_SLUG", "GITHUB_API_URL"):
        monkeypatch.delenv(name, raising=False)
    assert github_app.app_settings() is None and github_app.app_client() is None
    key_file = tmp_path / "app.pem"
    key_file.write_text(app_key()[0])
    monkeypatch.setenv("GITHUB_APP_ID", "9")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_PATH", str(key_file))
    settings = github_app.app_settings()
    assert settings is not None and settings["api_url"] == "https://api.github.com" and settings["app_id"] == "9"
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", app_key()[0].replace("\n", "\\n"))
    assert github_app.app_settings()["private_key"] == app_key()[0].strip()
    assert github_app.install_url("my-app") == "https://github.com/apps/my-app/installations/new"


# --- read helpers ---------------------------------------------------------------------------------------

def _page(items: list, next_url: str | None = None, wrap: str | None = None):
    headers = {"Link": f'<{next_url}>; rel="next", <{next_url}>; rel="last"'} if next_url else {}
    return 200, ({"total_count": 3, wrap: items} if wrap else items), headers


def test_read_helpers_against_recorded_shapes():
    repo = "/repos/acme/shop"
    sha = "abc123"
    fake = FakeGitHub({
        f"GET {repo}/installation": {"id": INSTALLATION, "account": {"login": "acme", "type": "Organization"},
                                     "repository_selection": "selected", "app_id": 12345},
        f"GET {repo}": {"id": 5, "full_name": "acme/shop", "default_branch": "trunk", "private": True, "archived": False},
        f"GET {repo}/contents/ticket-runner.yml": contents("ticket-runner.yml", "version: 1\n", "blob1"),
        f"GET {repo}/contents/docs": [
            {"type": "file", "name": "a.md", "path": "docs/a.md", "sha": "s1", "size": 3},
            {"type": "dir", "name": "sub", "path": "docs/sub", "sha": "s2", "size": 0}],
        f"GET {repo}/git/trees/main": {"sha": "t1", "truncated": False, "tree": [
            {"path": "docs", "mode": "040000", "type": "tree", "sha": "s0"},
            {"path": "docs/a.md", "mode": "100644", "type": "blob", "sha": "s1", "size": 3}]},
        f"GET {repo}/pulls/7": {"number": 7, "state": "open", "merged": False, "mergeable": True,
                                "head": {"ref": "T-1", "sha": sha}, "base": {"ref": "main"}, "user": {"login": "alice"}},
        f"GET {repo}/pulls/7/files?per_page=100": _page([{"filename": "a.py", "status": "modified", "patch": "@@"}],
                                                        f"{API}{repo}/pulls/7/files?per_page=100&page=2"),
        f"GET {repo}/pulls/7/files?per_page=100&page=2": _page([{"filename": "b.py", "status": "added"}]),
        f"GET {repo}/pulls/7/reviews": [{"id": 1, "user": {"login": "bob"}, "state": "APPROVED", "commit_id": sha}],
        f"GET {repo}/pulls/7/comments": [{"id": 2, "user": {"login": "bob"}, "body": "nit", "path": "a.py", "line": 3}],
        f"GET {repo}/issues/7/comments": [{"id": 3, "user": {"login": "carol"}, "body": "LGTM"}],
        f"GET {repo}/commits/{sha}/check-runs?per_page=100": _page(
            [{"name": "lint", "status": "completed", "conclusion": "success"}],
            f"{API}{repo}/commits/{sha}/check-runs?per_page=100&page=2", wrap="check_runs"),
        f"GET {repo}/commits/{sha}/check-runs?per_page=100&page=2": _page(
            [{"name": "test", "status": "in_progress", "conclusion": None}], wrap="check_runs"),
        f"GET {repo}/commits/{sha}/status": {"state": "pending", "sha": sha, "total_count": 1,
                                             "statuses": [{"context": "ci/legacy", "state": "pending"}]},
    })
    app = make_client(fake)
    from _github_fixtures import WRITE_PERMISSIONS

    assert app.find_installation("acme", "shop") == {"id": INSTALLATION, "account": "acme", "repository_selection": "selected",
                                                     "permissions": WRITE_PERMISSIONS}
    assert fake.requests[-1].headers["authorization"].startswith("Bearer ")
    assert app.find_installation("acme", "missing") is None
    assert app.repo_info(INSTALLATION, "acme", "shop")["default_branch"] == "trunk"
    assert fake.requests[-1].headers["authorization"] == "token " + TOKEN
    f = app.file_contents(INSTALLATION, "acme", "shop", "ticket-runner.yml", "main")
    assert f == {"path": "ticket-runner.yml", "sha": "blob1", "size": 11, "content": "version: 1\n"}
    assert fake.requests[-1].url.params["ref"] == "main"
    assert app.file_contents(INSTALLATION, "acme", "shop", "nope.md", "main") is None
    with pytest.raises(GitHubAppError):
        app.file_contents(INSTALLATION, "acme", "shop", "docs", "main")
    assert [e["path"] for e in app.list_directory(INSTALLATION, "acme", "shop", "docs", "main")] == ["docs/a.md", "docs/sub"]
    assert app.list_directory(INSTALLATION, "acme", "shop", "gone", "main") is None
    tree = app.tree(INSTALLATION, "acme", "shop", "main")
    assert tree["truncated"] is False and tree["entries"][1] == {"path": "docs/a.md", "type": "blob", "sha": "s1", "size": 3, "mode": "100644"}
    assert fake.requests[-1].url.params["recursive"] == "1"
    assert app.pull_request(INSTALLATION, "acme", "shop", 7)["head"]["sha"] == sha
    assert app.pull_request(INSTALLATION, "acme", "shop", 8) is None
    assert [x["filename"] for x in app.pull_request_files(INSTALLATION, "acme", "shop", 7)] == ["a.py", "b.py"]
    assert app.pull_request_reviews(INSTALLATION, "acme", "shop", 7)[0]["state"] == "APPROVED"
    assert app.pull_request_review_comments(INSTALLATION, "acme", "shop", 7)[0]["line"] == 3
    assert app.issue_comments(INSTALLATION, "acme", "shop", 7)[0]["body"] == "LGTM"
    assert [r["name"] for r in app.check_runs(INSTALLATION, "acme", "shop", sha)] == ["lint", "test"]
    status = app.combined_status(INSTALLATION, "acme", "shop", sha)
    assert status["state"] == "pending" and status["statuses"][0]["context"] == "ci/legacy"
    # Only GET requests after the token: the client never writes.
    assert set(fake.paths()) - set(fake.paths("GET")) == {f"POST /app/installations/{INSTALLATION}/access_tokens"}


def test_errors_are_clean_and_carry_no_token():
    fake = FakeGitHub({"GET /repos/acme/shop": (403, {"message": "Resource not accessible by integration"})})
    app = make_client(fake)
    with pytest.raises(GitHubAppError) as e:
        app.repo_info(INSTALLATION, "acme", "shop")
    assert str(e.value) == "GitHub answered 403 to GET /repos/acme/shop: Resource not accessible by integration."
    assert e.value.status == 403 and TOKEN not in str(e.value)

    def boom(request):
        raise httpx.ConnectError("refused " + request.headers["authorization"])

    fake2 = FakeGitHub({"GET /repos/acme/shop": boom})
    with pytest.raises(GitHubAppError) as e2:
        make_client(fake2).repo_info(INSTALLATION, "acme", "shop")
    assert TOKEN not in str(e2.value) and "Could not reach GitHub" in str(e2.value)


def test_clean_github_repo():
    assert clean_github_repo(" acme/shop ") == "acme/shop"
    assert clean_github_repo("https://github.com/Acme/shop.git") == "Acme/shop"
    assert clean_github_repo("https://github.com/acme/shop/tree/main") == "acme/shop"
    assert clean_github_repo("https://github.com/acme/shop?tab=readme") == "acme/shop"
    assert clean_github_repo("git@github.com:acme/shop.git") == "acme/shop"
    assert clean_github_repo("") == ""
    for bad in ("acme", "-acme/shop", "acme/..", "ac me/shop"):
        with pytest.raises(ValueError):
            clean_github_repo(bad)


# --- the API --------------------------------------------------------------------------------------------

CONFIG = """version: 1
base_branch: main
requires: [git, node >= 20]
skills:
  always: [AGENTS.md]
  when_relevant: [.agents/skills/]
test: npm test
"""


def _shop_routes() -> dict:
    tree = [{"path": "AGENTS.md", "type": "blob", "sha": "x0", "size": 24},
            {"path": "docs/knowledge/README.md", "type": "blob", "sha": "xk", "size": 8},
            {"path": ".agents/skills/db/SKILL.md", "type": "blob", "sha": "x1", "size": 20},
            {"path": ".agents/skills/ui/SKILL.md", "type": "blob", "sha": "x2", "size": 20}]
    return repo_routes("acme/shop", {"ticket-runner.yml": CONFIG, "AGENTS.md": "# Agents\nRead me.\n",
                                     "docs/knowledge/README.md": "# Now\n",
                                     ".agents/skills/db/SKILL.md": "# DB <script>alert(1)</script>\n",
                                     ".agents/skills/ui/SKILL.md": "# UI\n"}, tree=tree)


def test_create_project_with_repo_not_installed_is_400_with_install_url(client, app_env):
    app_env.routes.update(repo_routes("acme/shop", installed=False))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": "acme/shop"}, headers=h)
    assert r.status_code == 400
    body = r.json()
    assert body["install_url"] == f"https://github.com/apps/{SLUG}/installations/new"
    assert "not installed" in body["error"] and "check again" in body["error"] and body["github_repo"] == "acme/shop"
    assert client.get("/api/projects").json()["projects"] == []  # nothing was created
    r = client.post("/api/projects", json={"name": "Shop", "github_repo": "not a repo"}, headers=h)
    assert r.status_code == 400 and "owner/name" in r.json()["error"]


def test_check_github_app_install_without_creating_a_project(client, app_env):
    app_env.routes.update(repo_routes("acme/shop", installed=False))
    r = client.get("/api/github/install", params={"github_repo": "https://github.com/acme/shop"})
    assert r.status_code == 401
    h = sign_in(client)
    r = client.get("/api/github/install", params={"github_repo": "https://github.com/acme/shop"}, headers=h)
    assert r.status_code == 400
    body = r.json()
    assert body["install_url"] == f"https://github.com/apps/{SLUG}/installations/new"
    assert "not installed" in body["error"] and body["github_repo"] == "acme/shop"
    assert client.get("/api/projects").json()["projects"] == []
    app_env.routes.update(repo_routes("acme/shop"))
    r = client.get("/api/github/install", params={"github_repo": "acme/shop"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["installed"] is True and r.json()["github_repo"] == "acme/shop"
    assert client.get("/api/projects").json()["projects"] == []


def test_create_without_app_configured_refuses_a_repo(client):
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "github_repo": "acme/shop"}, headers=h)
    assert r.status_code == 400 and "not configured" in r.json()["error"]
    assert make_project(client, h, name="Plain") > 0  # no repo: still fine


def test_create_project_installed_stores_repo_config_and_skills(client, app_env):
    app_env.routes.update(_shop_routes())
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": "https://github.com/acme/shop/tree/main"}, headers=h)
    assert r.status_code == 201, r.text
    project = r.json()["project"]
    assert project["github_repo"] == "acme/shop" and project["installed"] is True and project["review_threshold"] == 3
    pid = project["id"]
    view = client.get(f"/api/projects/{pid}/github").json()
    assert view["github_repo"] == "acme/shop" and view["installed"] is True and view["default_branch"] == "main"
    assert view["install_url"].endswith(f"/apps/{SLUG}/installations/new") and view["app_configured"] is True
    assert view["app_may_write"] is True
    assert view["config"]["error"] == "" and view["config"]["sha"] == "sha-ticket-runner.yml" and view["config"]["checked_at"]
    assert view["config"]["json"]["requires"] == [{"name": "git", "op": None, "version": None},
                                                  {"name": "node", "op": ">=", "version": "20"}]
    assert view["config"]["json"]["test"] == "npm test"
    assert [(s["path"], s["kind"]) for s in view["skills"]] == [
        ("AGENTS.md", "always"), (".agents/skills/db/SKILL.md", "when_relevant"), (".agents/skills/ui/SKILL.md", "when_relevant")]
    skill = client.get(f"/api/projects/{pid}/skills/.agents/skills/db/SKILL.md").json()
    assert skill["content"] == "# DB <script>alert(1)</script>\n" and skill["kind"] == "when_relevant"
    assert client.get(f"/api/projects/{pid}/skills/nope.md").status_code == 404
    # Never a write to GitHub.
    assert all(p.startswith("GET ") or p.endswith("/access_tokens") for p in app_env.paths())


def test_owner_edit_links_repo_and_unchanged_repo_is_not_rechecked(client, app_env):
    app_env.routes.update(_shop_routes())
    h = sign_in(client)
    pid = make_project(client, h, name="Shop")
    r = client.put(f"/api/projects/{pid}", json={"github_repo": "acme/other"}, headers=h)
    assert r.status_code == 400 and "install_url" in r.json()
    r = client.put(f"/api/projects/{pid}", json={"github_repo": "acme/shop", "review_threshold": 5}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["project"]["github_repo"] == "acme/shop" and r.json()["project"]["review_threshold"] == 5
    before = len(app_env.requests)
    app_env.routes.pop("GET /repos/acme/shop/installation")
    r = client.put(f"/api/projects/{pid}", json={"github_repo": "acme/shop", "name": "Shop 2"}, headers=h)
    assert r.status_code == 200 and r.json()["project"]["installed"] is True
    assert not any(p.endswith("/installation") for p in app_env.paths()[before:])
    assert client.put(f"/api/projects/{pid}", json={"review_threshold": 0}, headers=h).status_code == 400
    r = client.put(f"/api/projects/{pid}", json={"github_repo": ""}, headers=h)
    assert r.json()["project"]["github_repo"] == "" and r.json()["project"]["installed"] is False
    assert client.get(f"/api/projects/{pid}/github").json()["skills"] == []


@pytest.fixture
def shop_team(client, app_env, monkeypatch):
    app_env.routes.update(_shop_routes())
    admin = client
    ah = sign_in(admin)
    r = admin.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": "acme/shop"}, headers=ah)
    pid = r.json()["project"]["id"]
    admin.post(f"/api/projects/{pid}/documents", json={"role": "skill", "title": "Project skill",
               "body": "Required pull request section: `## Screenshots`\nRequired build command: `npm run build`\n"
                       "Ticket cleanup command: `pkill -f vite`\nAfter merge command: `make migrate`\n"}, headers=ah)
    admin.put(f"/api/projects/{pid}/style", json={"style": "<html><body>style</body></html>"}, headers=ah)
    alice = new_client(client)
    alh = login_as(alice, monkeypatch, "alice", 11)
    join_and_approve(alice, alh, admin, ah, pid)
    return {"admin": (admin, ah), "alice": (alice, alh), "pid": pid, "fake": app_env}


def test_refresh_is_owner_only_and_rereads(shop_team):
    admin, ah = shop_team["admin"]
    alice, alh = shop_team["alice"]
    pid, fake = shop_team["pid"], shop_team["fake"]
    assert alice.get(f"/api/projects/{pid}/github").status_code == 200
    assert alice.get(f"/api/projects/{pid}/skills/AGENTS.md").status_code == 200
    r = alice.post(f"/api/projects/{pid}/github/refresh", headers=alh)
    assert r.status_code == 403 and r.json()["error"] == OWNER_ONLY
    fake.routes["GET /repos/acme/shop/contents/ticket-runner.yml"] = contents("ticket-runner.yml", "version: 1\nreview:\n  merge_method: fast\n", "blob2")
    r = admin.post(f"/api/projects/{pid}/github/refresh", headers=ah)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["config"]["json"] is None and body["config"]["sha"] == "blob2"
    assert "line 3 (review.merge_method)" in body["config"]["error"] and body["notice"].startswith("Checked:")
    assert len(body["skills"]) == 3  # an invalid file leaves the cached skills alone


def test_export_returns_files_and_zip(shop_team):
    from ticket_runner.services.project_config import parse_config

    admin, ah = shop_team["admin"]
    alice, alh = shop_team["alice"]
    pid = shop_team["pid"]
    assert alice.get(f"/api/projects/{pid}/export").status_code == 403
    r = admin.get(f"/api/projects/{pid}/export")
    assert r.status_code == 200, r.text
    files = {f["path"]: f["content"] for f in r.json()["files"]}
    assert ".agents/skills/project-skill/SKILL.md" in files
    assert "docs/knowledge/big-picture.md" in files and files["docs/style.html"] == "<html><body>style</body></html>"
    assert files["CLAUDE.md"] == "@AGENTS.md\n" and "docs/knowledge/README.md" in files
    # The seeded runner rules (docs/skill.md) are served by the server, not exported.
    assert not any(p.startswith(".agents/skills/ticket-skill") for p in files)
    config = parse_config(files["ticket-runner.yml"])
    assert config.pull_request.required_sections == ["Screenshots"]
    assert config.build == ["npm run build"] and config.cleanup == ["pkill -f vite"] and config.after_merge == ["make migrate"]
    assert config.skills.always == [".agents/skills/project-skill/SKILL.md"]
    assert config.skills.when_relevant == ["docs/knowledge/big-picture.md", "docs/style.html", "docs/knowledge/README.md"]
    z = admin.get(f"/api/projects/{pid}/export", params={"format": "zip"})
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    assert "attachment" in z.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        assert sorted(zf.namelist()) == sorted(files)
        assert zf.read("ticket-runner.yml").decode() == files["ticket-runner.yml"]


def test_export_uses_checkout_skill_as_skill_must_change(client):
    h = sign_in(client)
    pid = make_project(client, h, name="Old", checkout_skill=".cursor/skills/p/SKILL.md")
    files = {f["path"]: f["content"] for f in client.get(f"/api/projects/{pid}/export").json()["files"]}
    from ticket_runner.services.project_config import parse_config

    config = parse_config(files["ticket-runner.yml"])
    assert config.pull_request.skill_must_change == ".cursor/skills/p/SKILL.md"
    assert config.skills.always == [".cursor/skills/p/SKILL.md"]


def test_refresh_without_app_is_503(client):
    h = sign_in(client)
    pid = make_project(client, h, name="Plain")
    assert client.post(f"/api/projects/{pid}/github/refresh", headers=h).status_code == 400  # no repo
    from ticket_runner.db import open_database

    db = open_database()
    db.execute("UPDATE projects SET github_repo = 'acme/shop' WHERE id = :id", {"id": pid})
    db.close()
    r = client.post(f"/api/projects/{pid}/github/refresh", headers=h)
    assert r.status_code == 503
    view = client.get(f"/api/projects/{pid}/github").json()
    assert view["app_configured"] is False and view["installed"] is False


# --- backfill-repos ------------------------------------------------------------------------------------

def test_backfill_repos_from_local_origin(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from ticket_runner.cli import app
    from ticket_runner.db import open_database
    from ticket_runner.services.projects import create_project

    gh_repo = tmp_path / "gh"
    bb_repo = tmp_path / "bb"
    for path, url in ((gh_repo, "https://x-access-token:SECRET@github.com/Acme/Shop.git"),
                      (bb_repo, "https://bitbucket.org/team/thing.git")):
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", url], check=True)
    monkeypatch.setenv("PROJECT_STORAGE", str(tmp_path / "storage"))
    db = open_database()
    a = int(create_project(db, "GH", str(gh_repo), "main", "", "A")["id"])
    b = int(create_project(db, "BB", str(bb_repo), "main", "", "B")["id"])
    c = int(create_project(db, "None", "", "main", "", "C")["id"])
    db.close()

    result = CliRunner().invoke(app, ["backfill-repos"])
    assert result.exit_code == 0, result.output
    assert "SECRET" not in result.output
    db = open_database()
    repos = {int(r["id"]): r["github_repo"] for r in db.execute("SELECT id, github_repo FROM projects").fetchall()}
    assert repos == {a: "acme/shop", b: "", c: ""}
    db.close()
    again = CliRunner().invoke(app, ["backfill-repos"])
    assert "already acme/shop" in again.output
