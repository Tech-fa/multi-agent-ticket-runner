"""CLI messages when a token cannot do a browser-only action, and when it has expired."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND / "tests"))
pytest.importorskip("ticket_runner", reason="the backend package is needed for this test")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from _api_fixtures import ADMIN_LOGIN, client, env, sign_in  # noqa: E402,F401
from _jobs_fixtures import member, project, user  # noqa: E402
from trun_cli import client as trun_client  # noqa: E402
from trun_cli import config  # noqa: E402
from trun_cli.main import app as trun_app  # noqa: E402

SERVER = "https://trun.test"


@pytest.fixture
def world(client, monkeypatch):  # noqa: F811
    from ticket_runner.db import open_database
    from ticket_runner.services.tokens import create_token

    db = open_database()
    tokens = {}
    users = {}
    try:
        pid = project(db)
        for login, gid, role, admin in (
            (ADMIN_LOGIN, 1, "owner", True),
            ("olga", 2, "owner", False),
            ("alice", 3, "member", False),
        ):
            users[login] = user(db, login, gid, admin=admin)
            member(db, pid, users[login], role)
            _, tokens[login] = create_token(db, int(users[login]["id"]), login + "-laptop")
    finally:
        db.close()
    monkeypatch.setattr(trun_client, "HTTP_FACTORY", lambda server: TestClient(client.app, base_url=server))
    config.update(server=SERVER)
    return {"tokens": tokens, "users": users, "pid": pid, "client": client, "monkeypatch": monkeypatch}


def trun(world, login: str, *args: str, code: int = 0) -> str:
    world["monkeypatch"].setenv("TRUN_TOKEN", world["tokens"][login])
    result = CliRunner().invoke(trun_app, list(args), catch_exceptions=False)
    assert result.exit_code == code, result.output
    return result.output


def test_project_create_says_to_use_the_browser(world):
    said = trun(world, ADMIN_LOGIN, "project", "create", "--name", "Shop", "--prefix", "SH", code=1)
    assert "browser" in said.lower()
    assert "Create project" in said or "create the project" in said.lower()


def test_design_says_to_use_the_browser(world):
    pid = str(world["pid"])
    said = trun(world, "olga", "design", "set", "--project", pid, "--theme", "warm-editorial", code=1)
    assert "browser" in said.lower()
    said = trun(world, "olga", "design", "skip", "--project", pid, code=1)
    assert "browser" in said.lower()
    # Status is a read: still allowed.
    assert "Design:" in trun(world, "olga", "design", "status", "--project", pid)


def test_export_needs_a_github_repository(world):
    from ticket_runner.db import open_database

    db = open_database()
    try:
        db.execute("UPDATE projects SET github_repo = '' WHERE id = :id", {"id": world["pid"]})
    finally:
        db.close()
    said = trun(world, "olga", "export", "--project", str(world["pid"]), code=1)
    assert "no GitHub repository" in said


def test_import_in_a_shared_project_is_a_proposal(world, tmp_path):
    path = tmp_path / "reqs.json"
    path.write_text('{"requirements": {"FR-01": {"kind": "functional", "text": "It works."}}}')
    said = trun(world, "olga", "import-requirements", "--project", str(world["pid"]), str(path))
    assert "proposal" in said.lower()


def test_expired_token_says_to_login_again(world):
    from ticket_runner.db import open_database

    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    db = open_database()
    try:
        db.execute("UPDATE api_tokens SET created_at = :t, last_used_at = :t", {"t": old})
    finally:
        db.close()
    said = trun(world, "olga", "project", "list", code=1)
    assert "trun login" in said
