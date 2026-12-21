"""The unattended-permissions warning: the first `trun work` (and `trun agent`) asks once; --yes skips it."""

from __future__ import annotations

import os
import stat

from typer.testing import CliRunner

from trun_cli import config, gh
from trun_cli.main import app as trun_app


def fake_bin(tmp_path, name: str):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return d


def run(*args, input=None):
    return CliRunner().invoke(trun_app, list(args), input=input, catch_exceptions=False)


def test_agent_warns_once_and_remembers(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "claude")) + os.pathsep + os.environ["PATH"])
    out = run("agent", "claude", input="n\n")
    assert out.exit_code == 1
    assert "permission prompts OFF" in out.output and "--permission-mode bypassPermissions" in out.output
    assert "temporary clone" in out.output and "git and GitHub (gh) credentials" in out.output
    assert "Not confirmed" in out.output
    assert config.load().get("accepted_unattended") is not True
    assert config.load()["agents"] == {}  # declined: the agent was not set
    out = run("agent", "claude", input="y\n")
    assert out.exit_code == 0, out.output
    assert config.load()["accepted_unattended"] is True and "Agent: claude" in out.output
    assert "accepted_unattended = true" in (config.config_path()).read_text()
    out = run("agent", "claude")  # asked once per machine
    assert out.exit_code == 0 and "permission prompts OFF" not in out.output


def test_agent_yes_skips_the_question(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "codex")) + os.pathsep + os.environ["PATH"])
    out = run("agent", "codex", "--yes")
    assert out.exit_code == 0, out.output
    assert "--dangerously-bypass-approvals-and-sandbox" in out.output and "[y/N]" not in out.output
    assert config.load()["accepted_unattended"] is True


def _work_ready(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "claude")) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(gh, "gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="claude")
    calls = []

    def no_job(self, *a, **kw):
        calls.append(a)
        return None

    monkeypatch.setattr("trun_cli.client.Api.next_job", no_job)
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: [{"id": 1, "name": "Test"}])
    return calls


def test_work_asks_before_the_first_job(tmp_path, monkeypatch):
    calls = _work_ready(tmp_path, monkeypatch)
    out = run("work", "--once", input="\n")  # the default is no
    assert out.exit_code == 1 and "Not confirmed" in out.output and calls == []
    out = run("work", "--once", input="y\n")
    assert out.exit_code == 0, out.output
    assert "No job right now." in out.output and len(calls) == 1
    out = run("work", "--once")
    assert out.exit_code == 0 and "permission prompts OFF" not in out.output


def test_work_yes_for_services(tmp_path, monkeypatch):
    calls = _work_ready(tmp_path, monkeypatch)
    out = run("work", "--once", "--yes")
    assert out.exit_code == 0, out.output
    assert "permission prompts OFF" in out.output and len(calls) == 1
    assert config.load()["accepted_unattended"] is True


def test_custom_flags_are_named_as_such(tmp_path, monkeypatch):
    calls = _work_ready(tmp_path, monkeypatch)
    config.set_agent_setting("claude", flags=["--output-format", "stream-json"])
    out = run("work", "--once", "-y")
    assert "the flags you set in config.toml" in out.output and calls
