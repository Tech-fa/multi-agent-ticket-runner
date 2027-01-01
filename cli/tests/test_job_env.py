"""Jobs get a short allowlist of environment variables, not the person's whole environment."""

from __future__ import annotations

import json
import os
import threading

import pytest
from typer.testing import CliRunner

from helpers import APP_TOKEN, approve_yml, bare_repo, fake_agent, fake_gh, trun_shim
from trun_cli import adapters, config, gh, jobrun
from trun_cli.client import Api
from trun_cli.main import app as trun_app


def _yml(setup_dump: str) -> str:
    return (
        "version: 1\nrequires: [git]\n"
        "setup: [\"python3 -c \\\"import json,os; open(%r,'w').write(json.dumps(dict(os.environ)))\\\"\"]\n"
        % setup_dump
    )


class FakeApi(Api):
    def __init__(self) -> None:
        super().__init__("https://t.example", "tr_x")
        self.calls: list[tuple] = []

    def heartbeat(self, run_id, usage=None):
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        return {"run_id": run_id}

    def release(self, run_id, reason, usage=None, usage_limit=False):
        self.calls.append(("release", reason))
        return {"run_id": run_id}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        self.calls.append(("done",))
        return {"run_id": run_id}

    def final_usage(self, run_id, usage):
        pass

    def file_bytes(self, url):
        return b""

    def github_token(self, run_id):
        from datetime import datetime, timedelta, timezone

        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": APP_TOKEN, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}


def _machine(tmp_path, monkeypatch, yml):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes, yml=yml)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    return bin_dir


def _job():
    return {"run_id": "run_S-1", "kind": "implement",
            "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
            "lease_expires_at": "x", "config": {}, "brief": "# Ticket S-1\n",
            "ticket": {"key": "S-1", "pr_urls": [], "files": []}}


def test_job_env_keeps_the_allowlist_and_drops_the_rest(monkeypatch):
    source = {
        "PATH": "/bin", "HOME": "/home/t", "USER": "t", "LOGNAME": "t", "SHELL": "/bin/zsh",
        "LANG": "C", "LC_ALL": "C", "TERM": "xterm", "TZ": "UTC", "TMPDIR": "/tmp",
        "HTTP_PROXY": "http://p", "https_proxy": "http://p", "NO_PROXY": "localhost",
        "SSL_CERT_FILE": "/ca.pem", "SSL_CERT_DIR": "/certs", "NODE_EXTRA_CA_CERTS": "/ca.pem",
        "XDG_CONFIG_HOME": "/xdg", "DOCKER_HOST": "unix:///var/run/docker.sock",
        "AWS_SECRET_ACCESS_KEY": "aws-secret", "TRUN_TOKEN": "tr_secret",
        "ANTHROPIC_API_KEY": "sk-ant", "DATABASE_URL": "postgres://x",
        "GH_TOKEN": "should-not-copy",
    }
    env = gh.job_env(base=source, gh_token="gho_job")
    for name in ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TERM", "TZ", "TMPDIR",
                 "HTTP_PROXY", "https_proxy", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
                 "NODE_EXTRA_CA_CERTS", "XDG_CONFIG_HOME", "DOCKER_HOST"):
        assert env[name] == source[name]
    assert env["GH_TOKEN"] == "gho_job"
    assert env["GH_PROMPT_DISABLED"] == "1" and env["GIT_TERMINAL_PROMPT"] == "0"
    for name in ("AWS_SECRET_ACCESS_KEY", "TRUN_TOKEN", "ANTHROPIC_API_KEY", "DATABASE_URL"):
        assert name not in env


def test_env_keep_adds_names_and_prefixes_but_never_trun_token(monkeypatch):
    source = {"PATH": "/bin", "HOME": "/h", "MY_FLAG": "1", "MY_OTHER": "2", "SKIP_ME": "3",
              "TRUN_TOKEN": "tr_secret", "KEEP_PREFIX_A": "a"}
    env = gh.job_env(base=source, env_keep=["MY_FLAG", "KEEP_PREFIX_*", "TRUN_TOKEN"])
    assert env["MY_FLAG"] == "1" and env["KEEP_PREFIX_A"] == "a"
    assert "MY_OTHER" not in env and "SKIP_ME" not in env and "TRUN_TOKEN" not in env


def test_held_back_counts_variables_not_passed_to_the_job():
    source = {"PATH": "/bin", "HOME": "/h", "AWS_SECRET_ACCESS_KEY": "x", "TRUN_TOKEN": "t", "LC_ALL": "C"}
    assert gh.held_back_count(source) == 2


def test_each_adapter_names_only_its_own_sign_in_variables():
    source = {"ANTHROPIC_API_KEY": "a", "CLAUDE_CODE_OAUTH_TOKEN": "c", "CURSOR_API_KEY": "u",
              "OPENAI_API_KEY": "o", "CODEX_HOME": "/codex", "AWS_SECRET_ACCESS_KEY": "aws",
              "XAI_API_KEY": "x", "GROK_CODE_XAI_API_KEY": "g", "GROK_HOME": "/grok"}
    assert adapters.adapter("claude").env(source) == {
        "ANTHROPIC_API_KEY": "a", "CLAUDE_CODE_OAUTH_TOKEN": "c"}
    assert adapters.adapter("cursor").env(source) == {"CURSOR_API_KEY": "u"}
    assert adapters.adapter("codex").env(source) == {"OPENAI_API_KEY": "o", "CODEX_HOME": "/codex"}
    grok_env = adapters.adapter("grok").env(source)
    assert grok_env["XAI_API_KEY"] == "x" and grok_env["GROK_CODE_XAI_API_KEY"] == "g"
    assert grok_env["GROK_HOME"] == "/grok" and grok_env["CURSOR_API_KEY"] == "u"
    assert "AWS_SECRET_ACCESS_KEY" not in grok_env


def test_a_job_hides_secrets_from_setup_and_the_agent_except_its_own_sign_in(tmp_path, monkeypatch):
    setup_dump = tmp_path / "setup-env.json"
    yml = _yml(str(setup_dump))
    bin_dir = _machine(tmp_path, monkeypatch, yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setenv("TRUN_TOKEN", "tr_secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-job")
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-secret")
    monkeypatch.setenv("KEEP_ME", "kept")
    config.update(agent="claude", env_keep=["KEEP_ME", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                            "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"])
    dump = tmp_path / "agent-env.json"
    fake_agent(bin_dir, "claude", f"""\
        import json
        open({str(dump)!r}, "w").write(json.dumps(dict(os.environ)))
        sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
        """)
    api = FakeApi()
    settings = jobrun.Settings(machine="box", agent="claude", heartbeat_seconds=60, log_seconds=0.2)
    runner = jobrun.JobRunner(api, _job(), settings, threading.Event(), say=lambda _t: None)
    runner.run()
    assert ("done",) in api.calls, api.calls
    agent_env = json.loads(dump.read_text())
    setup_env = json.loads(setup_dump.read_text())
    for env in (agent_env, setup_env):
        assert "AWS_SECRET_ACCESS_KEY" not in env
        assert "TRUN_TOKEN" not in env
        assert env.get("PATH") and env.get("HOME")
        assert env.get("KEEP_ME") == "kept"
        assert env.get("TRUN_RUN_ID") == "run_S-1"
        assert env.get("TRUN_WORKSPACE")
        assert env.get("TRUN_HOME")
        assert env.get("GH_CONFIG_DIR", "").endswith("/gh")
        assert "GH_TOKEN" not in env
        assert env.get("TMPDIR", "").endswith("/tmp")
    assert agent_env.get("ANTHROPIC_API_KEY") == "sk-ant-job"
    assert "CURSOR_API_KEY" not in agent_env
    assert "ANTHROPIC_API_KEY" not in setup_env
    assert "CURSOR_API_KEY" not in setup_env


def _agent_env_of_a_job(tmp_path, monkeypatch, agent):
    bin_dir = _machine(tmp_path, monkeypatch, "version: 1\n")
    config.update(agent=agent)
    dump = tmp_path / "agent-env.json"
    fake_agent(bin_dir, agent, f"""\
        open({str(dump)!r}, "w").write(json.dumps(dict(os.environ)))
        sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
        """)
    api = FakeApi()
    settings = jobrun.Settings(machine="box", agent=agent, heartbeat_seconds=60, log_seconds=0.2)
    jobrun.JobRunner(api, _job(), settings, threading.Event(), say=lambda _t: None).run()
    assert ("done",) in api.calls, api.calls
    return json.loads(dump.read_text())


@pytest.mark.parametrize("own_value", [None, "/person/claude-tmp"])
def test_a_claude_job_keeps_claudes_temp_files_in_the_workspace(tmp_path, monkeypatch, own_value):
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
    if own_value is not None:
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", own_value)
    env = _agent_env_of_a_job(tmp_path, monkeypatch, "claude")
    assert env["CLAUDE_CODE_TMPDIR"] == env["TRUN_WORKSPACE"] + "/tmp"


def test_other_agents_do_not_get_claudes_temp_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", "/person/claude-tmp")
    assert "CLAUDE_CODE_TMPDIR" not in _agent_env_of_a_job(tmp_path, monkeypatch, "codex")


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_a_job_keeps_zsh_here_documents_in_the_workspace(tmp_path, monkeypatch, agent):
    monkeypatch.setenv("TMPPREFIX", "/person/zsh")
    env = _agent_env_of_a_job(tmp_path, monkeypatch, agent)
    assert env["TMPPREFIX"] == env["TRUN_WORKSPACE"] + "/tmp/zsh"


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_the_practice_job_sets_the_same_temp_folder_as_a_real_job(tmp_path, monkeypatch, agent):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dump = tmp_path / "agent-env.json"
    fake_agent(bin_dir, agent, f"""\
        open({str(dump)!r}, "w").write(json.dumps(dict(os.environ)))
        """)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", "/person/claude-tmp")
    # The fake agent does none of the practice steps, so the command itself fails; only its environment matters.
    CliRunner().invoke(trun_app, ["agent", "test", agent, "--yes"], catch_exceptions=False)
    env = json.loads(dump.read_text())
    assert env.get("CLAUDE_CODE_TMPDIR") == (env["TMPDIR"] if agent == "claude" else None)
    assert env["TMPPREFIX"] == env["TMPDIR"] + "/zsh"


def test_config_show_lists_env_keep(trun_home):
    config.update(env_keep=["MY_FLAG", "MY_PREFIX_*"])
    result = CliRunner().invoke(trun_app, ["config-show"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    shown = json.loads(result.output.split("\n", 1)[1])
    assert shown["env_keep"] == ["MY_FLAG", "MY_PREFIX_*"]


def test_work_prints_how_many_variables_were_held_back(tmp_path, monkeypatch):
    d = tmp_path / "bin"
    d.mkdir()
    p = d / "claude"
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | 0o111)
    monkeypatch.setenv("PATH", str(d) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(gh, "gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    config.update(server="https://t.example", agent="claude", accepted_unattended=True)
    monkeypatch.setattr("trun_cli.client.Api.next_job", lambda *a, **k: None)
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: [{"id": 5, "name": "Shop"}])
    result = CliRunner().invoke(trun_app, ["work", "--once", "--project", "shop"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "held back" in result.output.lower()
    assert "env_keep" in result.output
