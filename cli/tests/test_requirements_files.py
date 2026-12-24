"""`trun export-requirements` and `trun import-requirements` against the real backend, served in-process
(no network): an owner exports a backlog from one project and imports it into another; a member's import
becomes a proposal; --check changes nothing."""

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

from _api_fixtures import client, env, sign_in  # noqa: E402,F401
from _core_fixtures import sample_with_requirements  # noqa: E402
from _jobs_fixtures import member, user  # noqa: E402
from trun_cli import client as trun_client  # noqa: E402
from trun_cli import config  # noqa: E402
from trun_cli.main import app as trun_app  # noqa: E402

SERVER = "https://trun.test"


@pytest.fixture
def world(client, monkeypatch):  # noqa: F811
    from ticket_runner.db import open_database
    from ticket_runner.services.tokens import create_token

    h = sign_in(client)
    pids = []
    for name, prefix in (("Shop", "S"), ("Shop Copy", "C")):
        r = client.post("/api/projects", json={"name": name, "key_prefix": prefix}, headers=h)
        assert r.status_code == 201, r.text
        pids.append(r.json()["project"]["id"])
    raw = json.dumps(sample_with_requirements()).encode()
    r = client.post(f"/api/projects/{pids[0]}/import", files={"work_items": ("w.json", raw, "application/json")}, headers=h)
    assert r.status_code == 200, r.text
    db = open_database()
    tokens = {}
    try:
        for login, gid, role in (("olga", 1, "owner"), ("alice", 2, "member")):
            u = user(db, login, gid)
            _, tokens[login] = create_token(db, int(u["id"]), login + "-laptop")
            for pid in pids:
                member(db, pid, u, role)
    finally:
        db.close()
    monkeypatch.setattr(trun_client, "HTTP_FACTORY", lambda server: TestClient(client.app, base_url=server))
    config.update(server=SERVER)
    return {"pids": pids, "tokens": tokens, "client": client, "h": h, "monkeypatch": monkeypatch}


def trun(world, login: str, *args: str, code: int = 0) -> str:
    world["monkeypatch"].setenv("TRUN_TOKEN", world["tokens"][login])
    result = CliRunner().invoke(trun_app, list(args), catch_exceptions=False)
    assert result.exit_code == code, result.output
    return result.output


def catalogue(world, pid: int) -> dict:
    rows = world["client"].get(f"/api/projects/{pid}/requirements").json()["rows"]
    return {r["id"]: r["requirement"] for r in rows}


def test_export_a_backlog_and_import_it_into_another_project(world, tmp_path):
    source, target = world["pids"]
    out = tmp_path / "backlog.json"
    said = trun(world, "alice", "export-requirements", "--project", str(source), "--backlog", "-o", str(out))
    assert "3 requirements, 3 work items" in said
    doc = json.loads(out.read_text())
    assert [i["id"] for i in doc["work_items"]] == ["WI-001", "WI-002", "WI-003"] and doc["exported_from"]["project"] == "Shop"

    # The work item keys are global, so move them aside on the source before importing into the target.
    from ticket_runner.db import open_database

    db = open_database()
    try:
        db.execute("DELETE FROM tickets WHERE project_id = :p", {"p": source})
    finally:
        db.close()

    said = trun(world, "olga", "import-requirements", "--project", str(target), str(out), "--check")
    assert said.startswith("OK: 3 work items, 2 epics, requirements 3 added") and "Nothing imported" in said
    assert catalogue(world, target) == {}

    said = trun(world, "olga", "import-requirements", "--project", str(target), str(out))
    assert "3 created" in said and "applied directly" in said
    assert set(catalogue(world, target)) == {"FR-REG-04", "NFR-SEC-01", "TR-01"}


def test_requirements_to_stdout_and_a_members_import_is_a_proposal(world, tmp_path):
    source, target = world["pids"]
    printed = trun(world, "alice", "export-requirements", "--project", str(source))
    doc = json.loads(printed)
    assert doc["work_items"] == [] and set(doc["requirements"]) == {"FR-REG-04", "NFR-SEC-01", "TR-01"}
    path = tmp_path / "reqs.json"
    path.write_text(printed)

    said = trun(world, "alice", "import-requirements", "--project", str(target), str(path), "--reason", "Same catalogue.")
    assert "proposal #" in said
    assert catalogue(world, target) == {}
    proposals = world["client"].get(f"/api/projects/{target}/proposals").json()["proposals"]
    pending = [p for p in proposals if p["kind"] == "import" and p["status"] == "pending"]
    assert len(pending) == 1 and pending[0]["reason"] == "Same catalogue."

    trun(world, "alice", "export-requirements", "--project", "999", code=1)
