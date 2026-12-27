"""`trun export` adds the knowledge layout and never overwrites a file."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND / "tests"))
pytest.importorskip("ticket_runner", reason="the backend package is needed for this test")

from fastapi.testclient import TestClient  # noqa: E402

from _api_fixtures import ADMIN_LOGIN, client, env, sign_in  # noqa: E402,F401
from _github_fixtures import app_env, repo_routes  # noqa: E402,F401
from _jobs_fixtures import user  # noqa: E402
from helpers import fake_gh, git  # noqa: E402
from trun_cli import client as trun_client  # noqa: E402
from trun_cli import config  # noqa: E402
from trun_cli.main import app as trun_app  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

SERVER = "https://trun.test"
REPO = "acme/shop"


def _bare_without_layout(root: Path) -> Path:
    """A remote whose main branch has a README and an AGENTS.md the export must keep."""
    owner, name = REPO.split("/")
    bare = root / owner / (name + ".git")
    bare.parent.mkdir(parents=True, exist_ok=True)
    git("init", "--quiet", "--bare", "--initial-branch=main", str(bare))
    seed = root / "seed-shop"
    git("init", "--quiet", "--initial-branch=main", str(seed))
    (seed / "README.md").write_text("shop\n")
    (seed / "AGENTS.md").write_text("# Keep me\n")
    git("add", "-A", cwd=seed)
    git("commit", "--quiet", "-m", "seed", cwd=seed)
    git("push", "--quiet", str(bare), "main", cwd=seed)
    return bare


@pytest.fixture
def world(client, app_env, tmp_path, monkeypatch):  # noqa: F811
    from ticket_runner.db import open_database
    from ticket_runner.services.tokens import create_token

    app_env.routes.update(repo_routes(REPO, {"README.md": "shop\n", "AGENTS.md": "# Keep me\n"}))
    db = open_database()
    try:
        admin = user(db, ADMIN_LOGIN, 1, admin=True)
        _, token = create_token(db, int(admin["id"]), "admin-laptop")
    finally:
        db.close()
    monkeypatch.setattr(trun_client, "HTTP_FACTORY", lambda server: TestClient(client.app, base_url=server))
    config.update(server=SERVER, env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"])
    monkeypatch.setenv("TRUN_TOKEN", token)
    remotes = tmp_path / "remotes"
    remote = _bare_without_layout(remotes)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh_log = tmp_path / "gh.log"
    gh_log.touch()
    fake_gh(bin_dir, gh_log)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for key, value in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                       ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(key, value)
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S", "github_repo": REPO}, headers=h)
    assert r.status_code == 201, r.text
    return {"pid": r.json()["project"]["id"], "remote": remote}


def test_export_adds_the_template_and_does_not_overwrite(world):
    remote = world["remote"]
    result = CliRunner().invoke(trun_app, ["export", "--project", str(world["pid"])], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    shown = git("show", "trun-export:AGENTS.md", cwd=remote)
    assert shown == "# Keep me"
    assert git("show", "trun-export:CLAUDE.md", cwd=remote).strip() == "@AGENTS.md"
    names = git("ls-tree", "-r", "--name-only", "trun-export", cwd=remote)
    assert "ticket-runner.yml" not in names.splitlines()
    assert "docs/knowledge/README.md" in names.splitlines()
