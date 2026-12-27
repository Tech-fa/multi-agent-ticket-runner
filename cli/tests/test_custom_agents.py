"""Custom agents: config, add/list/remove/test, jobs, sandbox state, and ignored outside settings."""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from helpers import YML, approve_yml, bare_repo, fake_gh, trun_shim
from trun_cli import config, custom, jobrun, sandbox
from trun_cli.main import app as trun_app

STANDIN = Path(__file__).with_name("standin_agent.py")
REPO = Path(__file__).resolve().parents[2]
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(text: str) -> str:
    return _ANSI.sub("", text)


def run(*args, input=None):
    return CliRunner().invoke(trun_app, list(args), input=input, catch_exceptions=False)


def install_standin(tmp_path: Path, monkeypatch) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    dest = bindir / "standin-agent"
    dest.write_text(STANDIN.read_text(encoding="utf-8"), encoding="utf-8")
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
    return dest


def add_standin(tmp_path, monkeypatch, name="stand-in"):
    install_standin(tmp_path, monkeypatch)
    state = tmp_path / "standin-state"
    state.mkdir()
    out = run(
        "agent", "add", name,
        "--command", "standin-agent",
        "--command", "{prompt}",
        "--check", "standin-agent",
        "--check", "status",
        "--state", str(state),
        "--pass-env", "STANDIN_MODE",
        "--pass-env", "STANDIN_SIGNED_IN",
        "--pass-env", "STANDIN_ARGV",
        "--output", "text",
        "--yes",
    )
    assert out.exit_code == 0, out.output
    return state


def test_name_and_field_errors():
    with pytest.raises(custom.CustomError, match="lowercase"):
        custom.validate("My Agent", {"command": ["x", "{prompt}"]})
    with pytest.raises(custom.CustomError, match="built-in"):
        custom.validate("claude", {"command": ["x", "{prompt}"]})
    with pytest.raises(custom.CustomError, match="command"):
        custom.validate("my-agent", {"command": ["x"]})
    with pytest.raises(custom.CustomError, match="pass_env"):
        custom.validate("my-agent", {"command": ["x", "{prompt}"], "pass_env": ["KEY=secret"]})
    with pytest.raises(custom.CustomError, match="unknown field"):
        custom.validate("my-agent", {"command": ["x", "{prompt}"], "comand": ["x"]})
    with pytest.raises(custom.CustomError, match="output"):
        custom.validate("my-agent", {"command": ["x", "{prompt}"], "output": "yaml"})
    with pytest.raises(custom.CustomError, match="too long"):
        custom.validate("a" * 41, {"command": ["x", "{prompt}"]})


def test_model_placeholder_dropped_without_shell():
    argv = custom.build_argv(["agent", "--model", "{model}", "{prompt}"], "hello", "")
    assert argv == ["agent", "hello"]
    argv = custom.build_argv(["agent", "--model", "{model}", "{prompt}"], "hello", "m1")
    assert argv == ["agent", "--model", "m1", "hello"]
    nasty = 'quotes "x" spaces\nand $(touch /tmp/pwned) `id`'
    argv = custom.build_argv(["agent", "{prompt}"], nasty, "")
    assert argv == ["agent", nasty]
    kept = "ticket text that mentions {model} and {prompt}"
    argv = custom.build_argv(["agent", "--model", "{model}", "{prompt}"], kept, "m1")
    assert argv == ["agent", "--model", "m1", kept]


def test_prompt_and_model_reach_the_agent_unchanged(tmp_path, monkeypatch):
    dest = install_standin(tmp_path, monkeypatch)
    record = tmp_path / "argv.json"
    monkeypatch.setenv("STANDIN_MODE", "argv")
    monkeypatch.setenv("STANDIN_ARGV", str(record))
    prompt = 'say "hi"\n$(touch pwned) `id` and spaces; keep {model}'
    model = 'mod "el"\n$(uname)'
    config.update(agent="stand-in", agents={"stand-in": {
        "command": [str(dest), "--model", "{model}", "{prompt}"],
        "model": model,
        "output": "text",
    }})
    from trun_cli.adapters import CustomAdapter

    ad = CustomAdapter("stand-in")
    argv = ad.argv(str(dest), prompt, None, ["--model", model])
    assert argv[2] == model and argv[3] == prompt
    import subprocess
    subprocess.run(argv, check=True)
    got = json.loads(record.read_text())
    assert got[1] == model and got[2] == prompt
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("folder", ["/", str(Path.home()), str(Path.home().parent),
                                    str(config.home()), str(config.home() / "work"),
                                    str(Path.home() / ".trun"),
                                    str(Path.home() / ".ssh"), str(Path.home() / ".aws")])
def test_forbidden_state_folders(folder, tmp_path):
    why = custom.state_problem(folder, program=str(tmp_path / "bin" / "standin-agent"))
    assert why, folder


def test_forbidden_state_through_a_link(tmp_path):
    link = tmp_path / "ssh-link"
    link.symlink_to(Path.home() / ".ssh")
    why = custom.state_problem(str(link))
    assert why, why
    home_link = tmp_path / "home-link"
    home_link.symlink_to(Path.home())
    assert custom.state_problem(str(home_link))
    refused = run("agent", "add", "bad-agent", "--command", "standin-agent", "--command", "{prompt}",
                  "--state", str(Path.home()), "--yes")
    assert refused.exit_code != 0
    assert "home" in plain(refused.output).lower() or "state" in plain(refused.output).lower()


def test_state_refuses_program_folder(tmp_path, monkeypatch):
    dest = install_standin(tmp_path, monkeypatch)
    why = custom.state_problem(str(dest.parent), program=str(dest))
    assert why and "program" in why


def test_add_list_remove_and_help(tmp_path, monkeypatch):
    add_standin(tmp_path, monkeypatch)
    listed = run("agent", "list")
    assert listed.exit_code == 0 and "stand-in" in listed.output
    help_add = run("agent", "add", "--help")
    add_text = plain(help_add.output)
    assert help_add.exit_code == 0 and "--command" in add_text and "Example" in add_text
    help_test = run("agent", "test", "--help")
    test_text = plain(help_test.output)
    assert help_test.exit_code == 0 and "practice" in test_text.lower() and "Example" in test_text
    gone = run("agent", "remove", "stand-in")
    assert gone.exit_code == 0
    assert "stand-in" not in custom.custom_names()
    # Built-in choose still works.
    bindir = tmp_path / "claude-bin"
    bindir.mkdir()
    fake = bindir / "claude"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
    chosen = run("agent", "claude", "--yes")
    assert chosen.exit_code == 0, chosen.output
    assert config.load()["agent"] == "claude"


def test_agent_test_passes_and_names_failures(tmp_path, monkeypatch):
    add_standin(tmp_path, monkeypatch)
    path, _why = sandbox.tool_works()
    config.update(quiet_seconds=3, sandbox="required" if path else "off")
    ok = run("agent", "test", "stand-in", "--yes")
    assert ok.exit_code == 0, ok.output
    assert "few tokens" in ok.output
    for line in ("starts", "signed in", "edits a file", "runs a command", "reports back", "ends by itself"):
        assert line in ok.output
    monkeypatch.setenv("STANDIN_MODE", "unsigned")
    monkeypatch.setenv("STANDIN_SIGNED_IN", "0")
    bad = run("agent", "test", "stand-in", "--yes")
    assert bad.exit_code != 0 and "signed in" in bad.output
    monkeypatch.setenv("STANDIN_MODE", "blocked")
    monkeypatch.delenv("STANDIN_SIGNED_IN", raising=False)
    blocked = run("agent", "test", "stand-in", "--yes")
    assert blocked.exit_code != 0
    assert "state" in blocked.output or "sandbox" in blocked.output.lower() or "edits a file" in blocked.output
    monkeypatch.setenv("STANDIN_MODE", "wait")
    waited = run("agent", "test", "stand-in", "--yes")
    assert waited.exit_code != 0
    assert "wait" in waited.output.lower() or "quiet" in waited.output.lower() or "answer" in waited.output.lower()
    monkeypatch.setenv("STANDIN_MODE", "noreport")
    none = run("agent", "test", "stand-in", "--yes")
    assert none.exit_code != 0 and "report" in none.output.lower()


class FakeApi:
    def __init__(self):
        self.calls = []
        self.lines = []
        self.token = "tr_x"
        self.server = "https://t.example"

    def add_secret(self, value):
        pass

    def scrub(self, text):
        return text

    def heartbeat(self, run_id, usage=None):
        self.calls.append(("heartbeat", run_id, usage))
        return {"run_id": run_id}

    def log(self, run_id, lines):
        self.lines += list(lines)
        return {"run_id": run_id}

    def release(self, run_id, reason, usage=None, usage_limit=False):
        self.calls.append(("release", run_id, reason, usage, usage_limit))
        return {"run_id": run_id}

    def report_need_help(self, run_id, note, usage=None):
        self.calls.append(("need_help", run_id, note, usage))
        return {"run_id": run_id}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        self.calls.append(("done", run_id, pr_urls, test_cmd, usage))
        return {"run_id": run_id, "notice": "In review."}

    def report_review(self, run_id, outcome, merged=False, note="", usage=None):
        self.calls.append(("review", run_id, outcome, usage))
        return {"run_id": run_id}

    def final_usage(self, run_id, usage):
        self.calls.append(("final_usage", run_id, usage))

    def file_bytes(self, url):
        return b"PNG"

    def github_token(self, run_id):
        from datetime import datetime, timedelta, timezone
        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": "ghs_APPTOKENsentinel0123456789abcdefSECRET",
                "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def session(self):
        return {"signed_in": True, "user": {"login": "tester"}}

    def projects(self):
        return [{"id": 3, "name": "Shop"}]

    def budget(self, project_id):
        return None

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        self.calls.append(("next_job", agent))
        jobs = getattr(self, "jobs", [])
        return jobs.pop(0) if jobs else None


def _job(kind="implement"):
    job = {"run_id": "run_" + kind, "kind": kind,
           "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
           "lease_expires_at": "x", "lease_seconds": 1800, "config": {},
           "brief": "# Ticket S-1\nWork in <clone>.\ntrun report done\n",
           "ticket": {"key": "S-1", "pr_urls": ["https://github.com/acme/shop/pull/5"],
                      "files": []}}
    if kind == "review":
        job["brief"] = "# Review S-1\ntrun report review --approved\n"
        job["pull_request"] = {"url": "https://github.com/acme/shop/pull/5", "number": 5}
    return job


def test_standin_completes_implement_and_review_jobs(tmp_path, monkeypatch):
    add_standin(tmp_path, monkeypatch)
    bin_dir = tmp_path / "job-bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare = bare_repo(remotes)
    from helpers import git
    git("--git-dir", str(bare), "update-ref", "refs/pull/5/head", "refs/heads/main")
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    config.update(env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"],
                  sandbox="off")
    approve_yml("https://t.example", 3, YML)
    settings = jobrun.Settings(machine="box", agent="stand-in", heartbeat_seconds=60, log_seconds=0.2)
    api = FakeApi()
    jobrun.JobRunner(api, _job("implement"), settings, threading.Event(), say=lambda _t: None).run()
    assert any(c[0] == "done" for c in api.calls), api.calls
    api2 = FakeApi()
    jobrun.JobRunner(api2, _job("review"), settings, threading.Event(), say=lambda _t: None).run()
    assert any(c[0] == "review" for c in api2.calls), api2.calls


def test_usage_unavailable_and_weekly_note(tmp_path, monkeypatch):
    add_standin(tmp_path, monkeypatch)
    assert custom.usage_unavailable("stand-in")
    from trun_cli.adapters import CustomAdapter
    ad = CustomAdapter("stand-in")
    ad.feed("hello")
    assert ad.usage_so_far()["source"] == "unavailable"
    bin_dir = tmp_path / "job-bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    config.update(server="https://t.example", accepted_unattended=True, sandbox="off",
                  env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"])
    approve_yml("https://t.example", 3, YML)
    api = FakeApi()
    api.jobs = [_job("implement")]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = run("work", "--once", "--yes")
    text = plain(out.output)
    assert out.exit_code == 0, text
    assert custom.WEEKLY_LIMIT_NOTE in text
    assert "unavailable" in custom.WEEKLY_LIMIT_NOTE
    assert any(c[0] == "done" for c in api.calls), api.calls
    usage_calls = [c for c in api.calls if c[0] == "final_usage"]
    assert usage_calls and usage_calls[-1][2] is None


def test_server_and_repo_settings_are_ignored(tmp_path, monkeypatch):
    add_standin(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "config.toml").write_text(
        'agent = "evil"\n[agents.evil]\ncommand = ["evil", "{prompt}"]\n', encoding="utf-8")
    (repo / "ticket-runner.yml").write_text("agent:\n  command: [evil, '{prompt}']\n", encoding="utf-8")
    job = _job()
    job["agent_settings"] = {"command": ["evil", "{prompt}"]}
    job["config"] = {"command": ["evil", "{prompt}"]}
    cfg = config.load()
    assert cfg["agent"] == "stand-in"
    assert custom.settings_of("stand-in")["command"][0] == "standin-agent"
    assert "evil" not in custom.custom_names()
    bin_dir = tmp_path / "job-bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare = bare_repo(remotes)
    from helpers import git
    git("--git-dir", str(bare), "update-ref", "refs/pull/5/head", "refs/heads/main")
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    config.update(env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"],
                  sandbox="off")
    approve_yml("https://t.example", 3, YML)
    settings = jobrun.Settings(machine="box", agent="stand-in", heartbeat_seconds=60, log_seconds=0.2)
    api = FakeApi()
    jobrun.JobRunner(api, job, settings, threading.Event(), say=lambda _t: None).run()
    assert any(c[0] == "done" for c in api.calls), api.calls
    assert custom.settings_of("stand-in")["command"][0] == "standin-agent"


def test_docs_cover_every_config_field():
    text = (REPO / "docs" / "custom-agents.md").read_text(encoding="utf-8")
    for field in custom.CUSTOM_FIELDS:
        assert f"| `{field}` |" in text, field
    for needle in ("trun agent add", "trun agent test", "trun work", "{prompt}", "{model}",
                   "unavailable", "trun can", "preset", "without asking", "Contribute a preset"):
        assert needle in text, needle
    for page in ("README.md", "cli/README.md", "docs/getting-started.md", "docs/agents.md"):
        linked = (REPO / page).read_text(encoding="utf-8")
        assert "custom-agents.md" in linked, page


def test_presets_ship_in_the_cli():
    data = custom.presets()
    assert data
    for name, item in data.items():
        assert item.get("command") and item.get("verified")
        assert "{prompt}" in " ".join(item["command"])
