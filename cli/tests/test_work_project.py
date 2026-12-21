"""`trun work` and `trun next` pick one project per session (id, slug or name)."""

from __future__ import annotations

import os
import stat

from typer.testing import CliRunner

from trun_cli import config, gh
from trun_cli.main import app as trun_app
from trun_cli.project_cmd import choose_work_project, project_slug


def test_project_slug_matches_the_server():
    assert project_slug("Bookshelf App!") == "bookshelf-app"
    assert project_slug("Shop") == "shop"


def test_choose_by_slug_name_or_id():
    projects = [{"id": 3, "name": "Shop"}, {"id": 7, "name": "Billing API"}]
    assert choose_work_project(projects, "3")["name"] == "Shop"
    assert choose_work_project(projects, "shop")["id"] == 3
    assert choose_work_project(projects, "Shop")["id"] == 3
    assert choose_work_project(projects, "billing-api")["id"] == 7


def _work_env(tmp_path, monkeypatch, projects: list[dict]):
    d = tmp_path / "bin"
    d.mkdir()
    p = d / "claude"
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(d) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(gh, "gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="claude", accepted_unattended=True)
    calls: list[int | None] = []

    def next_job(self, machine, agent, kinds, project_id, **kw):
        calls.append(project_id)
        return None

    monkeypatch.setattr("trun_cli.client.Api.next_job", next_job)
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: projects)
    return calls


def test_work_passes_project_slug_to_the_server(tmp_path, monkeypatch):
    calls = _work_env(tmp_path, monkeypatch, [{"id": 5, "name": "Shop"}])
    result = CliRunner().invoke(trun_app, ["work", "--once", "--project", "shop"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert calls == [5]
    assert "project Shop (shop)" in result.output


def test_work_prompts_when_there_are_several_projects(tmp_path, monkeypatch):
    calls = _work_env(
        tmp_path,
        monkeypatch,
        [{"id": 1, "name": "Shop"}, {"id": 2, "name": "Warehouse"}],
    )
    result = CliRunner().invoke(
        trun_app, ["work", "--once"], input="warehouse\n", catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    assert calls == [2]
    assert "Choose a project" in result.output