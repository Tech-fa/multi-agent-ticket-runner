"""Agent model and review_model: config, CLI, and job argv."""

from __future__ import annotations

import os
import stat

import pytest
from typer.testing import CliRunner

from helpers import fake_agent
from trun_cli import adapters, config, gh, jobrun
from trun_cli.main import app as trun_app

pytest_plugins = ["test_jobrun"]

from test_jobrun import FakeApi, job, runner


def fake_bin(tmp_path, name: str):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return d


def cli(*args):
    return CliRunner().invoke(trun_app, list(args), catch_exceptions=False)


def test_config_model_helpers():
    s = {"args": [], "model": "opus", "review_model": "haiku"}
    assert config.agent_extra_args(s, "implement") == ["--model", "opus"]
    assert config.agent_extra_args(s, "review") == ["--model", "haiku"]
    assert config.agent_extra_args({"args": [], "model": "opus"}, "review") == ["--model", "opus"]
    assert config.agent_extra_args({"args": ["--model", "gpt-5"]}, "implement") == ["--model", "gpt-5"]
    assert config.agent_extra_args({"args": ["-m", "x"]}, "review") == ["-m", "x"]
    assert config.agent_extra_args({"args": ["--model=opus"]}, "implement") == ["--model=opus"]
    assert config.agent_extra_args({}, "implement") == []
    assert config.args_has_model_flag(["--foo", "--model", "x"])
    assert config.model_for_job({"model": "m"}, "draft") == "m"
    assert config.work_model_bit({"model": "opus"}) == ", model opus"
    assert config.work_model_bit({"model": "opus", "review_model": "haiku"}) == ", model opus (reviews haiku)"
    assert config.work_model_bit({}) == ""


def test_agent_cli_saves_and_clears_models(tmp_path, monkeypatch, trun_home):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "claude")) + os.pathsep + os.environ["PATH"])
    out = cli("agent", "claude", "-y", "--model", "opus-4")
    assert out.exit_code == 0, out.output
    assert config.agent_settings(config.load(), "claude")["model"] == "opus-4"
    out = cli("agent", "claude", "-y", "--review-model", "sonnet")
    assert out.exit_code == 0
    s = config.agent_settings(config.load(), "claude")
    assert s["model"] == "opus-4" and s["review_model"] == "sonnet"
    out = cli("agent", "claude", "-y", "--model", "")
    assert out.exit_code == 0
    s = config.agent_settings(config.load(), "claude")
    assert "model" not in s and s["review_model"] == "sonnet"
    out = cli("agent", "claude", "-y", "--review-model", "")
    assert "review_model" not in config.agent_settings(config.load(), "claude")


def test_agent_cli_rejects_model_when_args_has_one(tmp_path, monkeypatch, trun_home):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "claude")) + os.pathsep + os.environ["PATH"])
    config.set_agent_setting("claude", args=["--model", "legacy"])
    config.update(accepted_unattended=True)
    out = cli("agent", "claude", "-y", "--model", "opus")
    assert out.exit_code != 0 and "remove --model" in out.output and "args" in out.output
    assert config.agent_settings(config.load(), "claude") == {"args": ["--model", "legacy"]}


def test_agent_show_lists_review_command_when_different(tmp_path, monkeypatch, trun_home):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "claude")) + os.pathsep + os.environ["PATH"])
    config.update(accepted_unattended=True, agent="claude")
    config.set_agent_setting("claude", model="opus", review_model="haiku")
    out = cli("agent", "claude", "--show")
    assert out.exit_code == 0, out.output
    assert "Runs as:" in out.output and "--model opus" in out.output
    assert "Reviews run as:" in out.output and "--model haiku" in out.output


def _argv_from_log(ws_root) -> str:
    return (ws_root / "agent.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("kind,model_cfg,expected_flag", [
    ("implement", {"agent_model": "m-impl"}, "m-impl"),
    ("draft", {"agent_model": "m-draft"}, "m-draft"),
])
def test_job_passes_model_for_kind(machine, kind, model_cfg, expected_flag):  # noqa: F811
    api = FakeApi()
    body = "emit(usage(1, 1, 'x'))\n"
    fake_agent(machine["bin"], "claude", body)
    if kind == "draft":
        j = {"run_id": "run_d1", "kind": "draft", "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
             "lease_expires_at": "x", "lease_seconds": 1800, "config": {}, "brief": "# Draft\nWork in <clone>.\n",
             "draft": {"id": 7}}
    else:
        j = job(kind=kind, key="S-m" + kind)
    r = runner(api, j, body, machine, keep=True, **model_cfg)
    r.run()
    log = _argv_from_log(r.ws.root)
    assert f"--model {expected_flag}" in log
    assert log.count("--model") == 1


def test_work_start_line_names_model(tmp_path, monkeypatch, trun_home):
    monkeypatch.setenv("PATH", str(fake_bin(tmp_path, "claude")) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(gh, "gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="claude", accepted_unattended=True)
    config.set_agent_setting("claude", model="opus", review_model="haiku")
    asked = []
    monkeypatch.setattr("trun_cli.client.Api.next_job",
                        lambda self, *a, **kw: asked.append(kw) or None)
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: [{"id": 1, "name": "Test"}])
    out = cli("work", "--once", "-y")
    assert out.exit_code == 0, out.output
    assert "trun work: claude, model opus (reviews haiku)" in out.output
    assert asked and asked[0].get("model") == "opus" and asked[0].get("review_model") == "haiku"


def test_review_job_uses_review_model_argv(machine):  # noqa: F811
    """Review argv is built like implement but with review_model (no full prepare here)."""
    cfg = {"args": [], "model": "m-impl", "review_model": "m-rev"}
    assert config.agent_extra_args(cfg, "review") == ["--model", "m-rev"]
    s = jobrun.Settings(machine="box", agent="claude", agent_model="m-impl", agent_review_model="m-rev",
                        agent_args=[], log_seconds=0.2)
    extra = config.agent_extra_args({"args": s.agent_args, "model": s.agent_model, "review_model": s.agent_review_model},
                                    "review")
    argv = adapters.adapter("claude").argv("/bin/claude", "B", None, extra)
    assert argv.count("--model") == 1 and "m-rev" in argv


def test_job_omits_model_when_unset(machine):  # noqa: F811
    api = FakeApi()
    body = "emit(usage(1, 1, 'x'))\n"
    r = runner(api, job(), body, machine, keep=True)
    r.run()
    assert "--model" not in _argv_from_log(r.ws.root)


def test_job_does_not_duplicate_model_in_args(machine):  # noqa: F811
    api = FakeApi()
    body = "emit(usage(1, 1, 'x'))\n"
    r = runner(api, job(), body, machine, keep=True, agent_args=["--model", "from-args"], agent_model="ignored")
    r.run()
    log = _argv_from_log(r.ws.root)
    assert log.count("--model") == 1 and "from-args" in log