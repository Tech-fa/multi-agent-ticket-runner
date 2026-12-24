"""`trun design` against the real backend, served in-process (no network): list the starter themes, an owner sets up
a design from a theme, a member's description becomes a proposal, a second one is refused while the design ticket is
open, status shows each state, and skip / skip --undo."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND / "tests"))
pytest.importorskip("ticket_runner", reason="the backend package is needed for this test")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from _api_fixtures import client, env  # noqa: E402,F401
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
    try:
        pid = project(db)
        for login, gid, role in (("olga", 2, "owner"), ("alice", 3, "member")):
            u = user(db, login, gid)
            member(db, pid, u, role)
            _, tokens[login] = create_token(db, int(u["id"]), login + "-laptop")
    finally:
        db.close()
    monkeypatch.setattr(trun_client, "HTTP_FACTORY", lambda server: TestClient(client.app, base_url=server))
    config.update(server=SERVER)
    return {"tokens": tokens, "pid": pid, "monkeypatch": monkeypatch}


def trun(world, login: str, *args: str, code: int = 0) -> str:
    world["monkeypatch"].setenv("TRUN_TOKEN", world["tokens"][login])
    result = CliRunner().invoke(trun_app, list(args), catch_exceptions=False)
    assert result.exit_code == code, result.output
    return result.output  # stdout and stderr


def test_themes(world):
    out = trun(world, "alice", "design", "themes")
    assert "clean-light" in out and "dark-dashboard" in out and "warm-editorial" in out
    data = json.loads(trun(world, "alice", "design", "themes", "--json"))
    assert [t["id"] for t in data["themes"]] == ["clean-light", "dark-dashboard", "warm-editorial"]


def test_owner_sets_a_theme_and_status_follows(world):
    pid = str(world["pid"])
    assert "Design: missing (docs/design.html)" in trun(world, "olga", "design", "status", "--project", pid)
    out = trun(world, "olga", "design", "set", "--project", pid, "--theme", "warm-editorial")
    assert "the design ticket" in out and "Design: pending" in out and "Starter theme: warm-editorial" in out
    status = json.loads(trun(world, "alice", "design", "status", "--project", pid, "--json"))
    assert status["design"]["state"] == "pending" and status["design"]["ticket_key"]
    out = trun(world, "olga", "design", "set", "--project", pid, "--describe", "Anything calm and readable.", code=1)
    assert "still open" in out


def test_member_description_becomes_a_proposal(world):
    pid = str(world["pid"])
    out = trun(world, "alice", "design", "set", "--project", pid, "--describe", "Bright, playful, rounded corners.",
               "--reason", "We have a kids audience.")
    assert "Sent to the project owners for approval." in out and "Proposal" in out
    assert "Design: missing" in trun(world, "alice", "design", "status", "--project", pid)


def test_set_needs_exactly_one_source(world):
    pid = str(world["pid"])
    assert "one of them" in trun(world, "olga", "design", "set", "--project", pid, code=1)
    assert "one of them" in trun(world, "olga", "design", "set", "--project", pid, "--theme", "clean-light",
                                 "--describe", "Some long enough text.", code=1)
    assert "Unknown theme" in trun(world, "olga", "design", "set", "--project", pid, "--theme", "neon", code=1)


def test_skip_and_undo(world):
    pid = str(world["pid"])
    out = trun(world, "olga", "design", "skip", "--project", pid)
    assert "Skipped the design theme." in out and "Design: skipped" in out
    assert "Only a project owner" in trun(world, "alice", "design", "skip", "--project", pid, "--undo", code=1)
    assert "Design: missing" in trun(world, "olga", "design", "skip", "--project", pid, "--undo")
