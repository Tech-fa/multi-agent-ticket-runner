"""Grok Build as an agent, sign-in checks, early failures, and sandbox messages."""

from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from typer.testing import CliRunner

from helpers import APP_TOKEN, YML, approve_yml, bare_repo, executable, fake_agent, fake_gh, git, trun_shim
from trun_cli import adapters, config, jobrun, sandbox
from trun_cli.client import Api
from trun_cli.main import app as trun_app

UNSIGNED = """Couldn't save folder trust. Check that ~/.grok is writable, then run `grok --trust` in this folder.
Error: Not signed in. To authenticate without a browser, run:
  grok login --device-code
"""


class FakeApi(Api):
    def __init__(self) -> None:
        super().__init__("https://t.example", "tr_x")
        self.calls: list[tuple] = []
        self.jobs: list[dict] = []
        self.asked = 0

    def projects(self):
        return [{"id": 3, "name": "Shop"}]

    def budget(self, project_id):
        return None

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        self.asked += 1
        self.calls.append(("next_job", agent))
        return self.jobs.pop(0) if self.jobs else None

    def heartbeat(self, run_id, usage=None):
        self.calls.append(("heartbeat", run_id, usage))
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        self.calls.append(("log", run_id, lines))
        return {"run_id": run_id}

    def release(self, run_id, reason, usage=None, usage_limit=False):
        self.calls.append(("release", run_id, reason, usage))
        return {"run_id": run_id, "notice": "Released."}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        self.calls.append(("done", run_id, pr_urls, test_cmd, usage))
        return {"run_id": run_id, "notice": "In review."}

    def report_review(self, run_id, outcome, merged=False, note="", usage=None):
        self.calls.append(("review", run_id, outcome, merged, note, usage))
        return {"run_id": run_id, "notice": "Reviewed."}

    def final_usage(self, run_id, usage):
        self.calls.append(("final_usage", run_id, usage))

    def github_token(self, run_id):
        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": APP_TOKEN, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}


def grok_standin(bin_dir: Path, name: str, body: str, signed_in: bool = True) -> Path:
    home = Path(os.environ.get("HOME") or ".")
    auth = home / ".grok" / "auth.json"
    auth.parent.mkdir(parents=True, exist_ok=True)
    if signed_in:
        auth.write_text("{}\n")
    elif auth.exists():
        auth.unlink()
    return executable(bin_dir / name, f"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("grok 2.0.25")
    sys.exit(0)
if args[:2] == ["mcp", "list"] or args[:3] == ["mcp", "list", "--json"]:
    print("[]")
    sys.exit(0)
if args[:1] == ["models"]:
    print("grok-4")
    sys.exit(0)
prompt = sys.argv[sys.argv.index("-p") + 1] if "-p" in sys.argv[1:-1] else (sys.argv[-1] if sys.argv[1:] else "")
def emit(event):
    print(json.dumps(event) if not isinstance(event, str) else event, flush=True)
def sh(*cmd):
    done = subprocess.run(list(cmd), capture_output=True, text=True)
    if done.returncode != 0:
        print(done.stdout + done.stderr, file=sys.stderr)
        sys.exit(3)
    return done.stdout.strip()
{body}
""")


def job(kind="implement", key="S-1"):
    brief = "# Review " + key + "\nReview the pull request.\n" if kind == "review" else "# Ticket " + key + "\nWork.\n"
    return {"run_id": "run_" + key, "kind": kind,
            "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
            "lease_expires_at": "x", "lease_seconds": 1800, "config": {},
            "brief": brief, "ticket": {"key": key, "pr_urls": ["https://github.com/acme/shop/pull/5"], "files": []}}


def machine(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for key in ("XAI_API_KEY", "GROK_CODE_XAI_API_KEY", "CURSOR_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    config.update(env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"],
                  sandbox="off")
    approve_yml("https://t.example", 3, YML)
    return bin_dir


IMPLEMENT = r"""
emit({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "working"}]}})
open("cart.txt", "a").write("grok\n")
sh("git", "add", "-A")
sh("git", "commit", "-q", "-m", "S-1: grok")
sh("git", "push", "-q", "-u", "origin", "S-1")
url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
emit({"type": "result", "subtype": "success", "result": "ok",
      "usage": {"inputTokens": 3, "outputTokens": 1, "cacheReadTokens": 0, "cacheWriteTokens": 0}})
"""

REVIEW = r"""
emit({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "reviewing"}]}})
sh("trun", "report", "review", "--approved")
emit({"type": "result", "subtype": "success", "result": "ok",
      "usage": {"inputTokens": 2, "outputTokens": 1, "cacheReadTokens": 0, "cacheWriteTokens": 0}})
"""


def test_help_offers_grok_and_not_cursor():
    out = CliRunner().invoke(trun_app, ["--help"], catch_exceptions=False)
    agent = CliRunner().invoke(trun_app, ["agent", "--help"], catch_exceptions=False)
    text = out.output + agent.output
    assert "grok" in text.lower()
    assert "cursor" not in text.lower()


def test_agent_grok_then_work_runs_implement_and_review(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    grok_standin(bin_dir, "grok", IMPLEMENT)
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example")
    out = CliRunner().invoke(trun_app, ["agent", "grok", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert config.load()["agent"] == "grok"
    api = FakeApi()
    api.jobs = [job("implement", "S-1")]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert any(c[0] == "done" for c in api.calls), api.calls

    grok_standin(bin_dir, "grok", REVIEW)
    git("--git-dir", str(tmp_path / "remotes" / "acme" / "shop.git"),
        "update-ref", "refs/pull/5/head", "refs/heads/main")
    api = FakeApi()
    api.jobs = [job("review", "S-2")]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes", "--reviews-only"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert any(c[0] == "review" for c in api.calls), (out.output, api.calls)


def test_unsigned_grok_takes_no_job(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    grok_standin(bin_dir, "grok", "sys.exit(0)\n", signed_in=False)
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="grok", accepted_unattended=True)
    api = FakeApi()
    api.jobs = [job()]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code != 0
    assert "grok login" in out.output
    assert api.asked == 0


def test_unsigned_cursor_agent_that_is_grok_takes_no_job(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    grok_standin(bin_dir, "cursor-agent", "sys.exit(0)\n", signed_in=False)
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="cursor", accepted_unattended=True)
    api = FakeApi()
    api.jobs = [job()]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code != 0
    assert "grok login" in out.output
    assert api.asked == 0


def test_unsigned_output_is_not_a_sandbox_hint(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    grok_standin(bin_dir, "grok", "print(" + repr(UNSIGNED) + ", file=sys.stderr)\nsys.exit(1)\n")
    config.update(sandbox="auto")
    api = FakeApi()
    settings = jobrun.Settings(machine="box", agent="grok", heartbeat_seconds=60, log_seconds=0.2, sandbox=config.load())
    jobrun.JobRunner(api, job(), settings, threading.Event(), say=lambda _t: None).run()
    reason = [c[2] for c in api.calls if c[0] == "release"][0]
    assert "not signed in" in reason.lower()
    assert "sandbox_write" not in reason
    assert "Not signed in" in reason


def test_real_permission_error_still_names_the_path():
    session = sandbox.Session(cfg={}, workspace=None, tool="/usr/bin/sandbox-exec")
    hint = session.explain("Operation not permitted: '/some/path'")
    assert "/some/path" in hint and "sandbox_write" in hint
    command = "$ /Users/me/.local/bin/cursor-agent -p --force --output-format stream-json # Ticket RUN-96\n"
    assert session.explain(command + UNSIGNED) == ""
    assert session.explain(command + "Operation not permitted: '/some/path'").count("/some/path") >= 1


def test_three_early_failures_pause_and_work_resets(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    fake_agent(bin_dir, "claude", "print('boom', file=sys.stderr)\nsys.exit(1)\n")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="claude", accepted_unattended=True)
    api = FakeApi()
    api.jobs = [job(key="S-1"), job(key="S-2"), job(key="S-3"), job(key="S-4")]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = CliRunner().invoke(trun_app, ["work", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "3 times in a row" in out.output
    assert api.asked == 3

    fake_agent(bin_dir, "claude", """
emit(usage(1, 1, "m"))
print("boom", file=sys.stderr)
sys.exit(1)
""")
    api = FakeApi()
    api.jobs = [job(key="S-5"), job(key="S-6")]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    # A job that gets going resets the count: two such failures must not pause yet, so stop after they run.
    taken = {"n": 0}
    real_next = api.next_job

    def next_job(machine, agent, kinds=None, project_id=None, **kw):
        taken["n"] += 1
        if taken["n"] > 2:
            return None
        return real_next(machine, agent, kinds, project_id, **kw)

    api.next_job = next_job  # type: ignore[method-assign]
    # --once would only take one job; run two jobs that did work, then no job, with --once twice.
    api.jobs = [job(key="S-5")]
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "3 times in a row" not in out.output
    api.jobs = [job(key="S-6")]
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert "3 times in a row" not in out.output


def test_sandbox_profiles_let_grok_write_state_but_not_bin(tmp_path, monkeypatch):
    home = tmp_path / "home"
    grok = home / ".grok"
    (grok / "bin").mkdir(parents=True)
    (grok / "downloads").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GROK_HOME", raising=False)
    write = sandbox.write_paths({"sandbox": "auto"}, tmp_path / "ws", "grok")
    blocked = sandbox.no_write_paths("grok")
    assert any(sandbox.real(p) == sandbox.real(grok) for p in write)
    assert any(sandbox.real(p) == sandbox.real(grok / "bin") for p in blocked)
    mac = sandbox.macos_profile([], write, tmp_path / "ws", blocked)
    assert sandbox.real(grok) in mac
    deny_at = mac.rfind("(deny file-write*")
    assert deny_at != -1
    assert sandbox.real(grok / "bin") in mac[deny_at:]
    assert sandbox.real(grok / "downloads") in mac[deny_at:]
    linux = sandbox.bwrap_argv("bwrap", ["grok"], [], write, tmp_path / "ws", None, blocked)
    joined = " ".join(linux)
    assert sandbox.real(grok) in joined
    assert "--ro-bind " + sandbox.real(grok / "bin") in joined
    assert "--ro-bind " + sandbox.real(grok / "downloads") in joined


def test_cursor_setting_still_runs_old_cli_and_prints_the_move_note(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    executable(bin_dir / "cursor-agent", """#!/usr/bin/env python3
import json, subprocess, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("cursor-agent 2026.12.14")
    sys.exit(0)
if args[:1] == ["status"]:
    print("Logged in")
    sys.exit(0)
if args[:2] == ["mcp", "list"]:
    print("No MCP servers configured.")
    sys.exit(0)
prompt = sys.argv[-1]
def sh(*cmd):
    done = subprocess.run(list(cmd), capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(done.stdout + done.stderr)
    return done.stdout.strip()
print(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "working"}]}}), flush=True)
open("cart.txt", "a").write("cursor\\n")
sh("git", "add", "-A")
sh("git", "commit", "-q", "-m", "S-1: cursor")
sh("git", "push", "-q", "-u", "origin", "S-1")
url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
print(json.dumps({"type": "result", "result": "ok", "usage": {"inputTokens": 1, "outputTokens": 1, "cacheReadTokens": 0, "cacheWriteTokens": 0}}), flush=True)
""")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="cursor", accepted_unattended=True)
    api = FakeApi()
    api.jobs = [job()]
    monkeypatch.setattr("trun_cli.main.api_from_config", lambda *a, **k: api)
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "trun agent grok" in out.output
    assert any(c[0] == "done" for c in api.calls), (out.output, api.calls)
    assert api.calls[0] == ("next_job", "cursor") or any(c == ("next_job", "cursor") for c in api.calls)


def test_status_shows_program_version_and_sign_in(tmp_path, monkeypatch):
    bin_dir = machine(tmp_path, monkeypatch)
    grok_standin(bin_dir, "grok", "sys.exit(0)\n")
    config.update(agent="grok")
    out = CliRunner().invoke(trun_app, ["status"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "grok" in out.output and "2.0.25" in out.output and "signed in" in out.output
