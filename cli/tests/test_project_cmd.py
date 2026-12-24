"""`trun project` and `trun requirement` against the real backend, served in-process (no network): the admin
creates a project, an owner adds requirements directly, a member's become proposals, and the lists read back."""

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

from _api_fixtures import ADMIN_LOGIN, client, env  # noqa: E402,F401
from _jobs_fixtures import member, user  # noqa: E402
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
        for login, gid in ((ADMIN_LOGIN, 1), ("olga", 2), ("alice", 3)):
            users[login] = user(db, login, gid, admin=login == ADMIN_LOGIN)
            _, tokens[login] = create_token(db, int(users[login]["id"]), login + "-laptop")
    finally:
        db.close()
    monkeypatch.setattr(trun_client, "HTTP_FACTORY", lambda server: TestClient(client.app, base_url=server))
    config.update(server=SERVER)
    return {"tokens": tokens, "users": users, "monkeypatch": monkeypatch}


def trun(world, login: str, *args: str, code: int = 0) -> str:
    world["monkeypatch"].setenv("TRUN_TOKEN", world["tokens"][login])
    result = CliRunner().invoke(trun_app, list(args), catch_exceptions=False)
    assert result.exit_code == code, result.output
    return result.output


def add_members(world, pid: int) -> None:
    from ticket_runner.db import open_database

    db = open_database()
    try:
        member(db, pid, world["users"]["olga"], "owner")
        member(db, pid, world["users"]["alice"], "member")
    finally:
        db.close()


def test_admin_creates_a_project_and_reads_it_back(world):
    said = trun(world, ADMIN_LOGIN, "project", "create", "--name", "Shop", "--prefix", "SH", "--base", "develop",
                "--parallel", "2")
    assert said.startswith("Created project ") and "Shop (no repository yet), base develop, keys SH-N." in said
    pid = int(said.split()[2].rstrip(":"))

    listed = trun(world, ADMIN_LOGIN, "project", "list")
    assert f"{pid}  Shop  no repository  [admin]" in listed
    shown = trun(world, ADMIN_LOGIN, "project", "show", str(pid))
    assert "Base branch:      develop" in shown and "Tickets at once:  2" in shown and "Your role:        admin" in shown

    as_json = json.loads(trun(world, ADMIN_LOGIN, "project", "show", str(pid), "--json"))
    assert as_json["project"]["key_prefix"] == "SH" and "_status" not in as_json


def test_a_repository_needs_the_github_app(world):
    said = trun(world, ADMIN_LOGIN, "project", "create", "--name", "Shop", "--repo", "acme/shop", code=1)
    assert "Error: The GitHub App is not configured on this server" in said


def test_a_project_without_a_repository_is_the_admins(world):
    """Anyone may create a project, but only for a GitHub repository they can push to."""
    said = trun(world, "olga", "project", "create", "--name", "Mine", code=1)
    assert "You need write access" in said


def test_owner_adds_directly_and_member_proposes(world):
    pid = json.loads(trun(world, ADMIN_LOGIN, "project", "create", "--name", "Shop", "--json"))["project"]["id"]
    add_members(world, pid)

    said = trun(world, "olga", "requirement", "add", "--project", str(pid), "--kind", "functional",
                "--text", "A shopper pays by card.", "--priority", "must", "--area", "PAY")
    assert said.strip() == "Added FR-PAY-01."
    said = trun(world, "olga", "requirement", "add", "--project", str(pid), "--kind", "non_functional",
                "--text", "Checkout answers in 300 ms.", "--id", "NFR-PERF-01")
    assert said.strip() == "Added NFR-PERF-01."

    said = trun(world, "alice", "requirement", "add", "--project", str(pid), "--kind", "business",
                "--text", "Card fees stay under 2%.", "--reason", "From the finance call.")
    assert said.startswith("Proposed (proposal #") and "a project owner approves it" in said

    listed = trun(world, "alice", "requirement", "list", "--project", str(pid))
    lines = listed.strip().splitlines()
    assert len(lines) == 2  # the proposal is not in the catalogue until an owner approves it
    assert lines[0].startswith("FR-PAY-01") and "No ticket" in lines[0] and "must functional" in lines[0]
    assert lines[1].startswith("NFR-PERF-01")
    rows = json.loads(trun(world, "olga", "requirement", "list", "--project", str(pid), "--kind", "non-functional", "--json"))
    assert [r["id"] for r in rows] == ["NFR-PERF-01"]


def test_a_bad_requirement_shows_the_server_message(world):
    pid = json.loads(trun(world, ADMIN_LOGIN, "project", "create", "--name", "Shop", "--json"))["project"]["id"]
    said = trun(world, ADMIN_LOGIN, "requirement", "add", "--project", str(pid), "--kind", "wish", "--text", "x", code=1)
    assert "Error: Choose a requirement type." in said
    said = trun(world, ADMIN_LOGIN, "requirement", "list", "--project", "999", code=1)
    assert "Error: That project does not exist." in said
