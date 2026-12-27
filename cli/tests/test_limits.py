"""The agent's own usage limit: detection, give-back, the shared pause, and `trun work` waiting until the reset.

Limit fixtures:
- Claude: wording from https://code.claude.com/docs/en/errors and Claude Code 2.1.358 (`rate_limit_event`,
  `five_hour`, `You've hit your session limit`). Headless docs also name `usage_limit.resets_at`.
- Codex: rust-v0.44.0 `UsageLimitReachedError` ("You've hit your usage limit", "Try again in 15 minutes").
- Grok Build 2.0.25 binary usage-limit copy, in the documented headless `{"type":"error","message"}` shape.
  Official headless docs do not list the usage-limit sentences.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from typer.testing import CliRunner

from helpers import fake_agent
from test_jobrun import FakeApi, job, machine, review_job, runner, seed_pull_request  # noqa: F401
from trun_cli import adapters, config, gh, jobrun, limits, main
from trun_cli.client import Api
from trun_cli.main import app as trun_app

FIX = Path(__file__).parent / "fixtures"
T0 = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
RESET = T0 + timedelta(hours=5)


def run(*args):
    return CliRunner().invoke(trun_app, list(args), catch_exceptions=False)


def ready(tmp_path, monkeypatch) -> None:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / "claude"
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(d) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(gh, "gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent="claude", accepted_unattended=True)
    monkeypatch.setattr(Api, "projects", lambda self: [{"id": 1, "name": "Test"}])
    monkeypatch.setattr(Api, "budget", lambda self, project_id: None)


def fake_clock(monkeypatch):
    clock = {"t": T0.timestamp(), "waits": []}
    monkeypatch.setattr(main, "_now", lambda: clock["t"])
    monkeypatch.setattr(limits, "_now", lambda: clock["t"])
    monkeypatch.setattr(limits, "jitter", lambda: 0.0)
    return clock


def feed_fixture(name: str, agent: str):
    adapter = adapters.adapter(agent)
    for line in (FIX / name).read_text().splitlines():
        adapter.feed(line)
    return adapter


# --- detection ------------------------------------------------------------------------------------------------


def test_claude_codex_and_grok_limit_fixtures_are_recognised():
    claude = feed_fixture("claude_session_limit.jsonl", "claude")
    assert claude.limit is not None and claude.limit.kind == "session"
    assert claude.limit.resets_at == 1798383600
    chat = []
    a = adapters.adapter("claude")
    for line in (FIX / "claude_session_limit.jsonl").read_text().splitlines():
        chat += a.feed(line)
    assert not any(jobrun._chat_is_work(c) for c in chat if "session limit" in c)

    codex = feed_fixture("codex_usage_limit.jsonl", "codex")
    assert codex.limit is not None and "usage limit" in (codex.limit.message or "").lower()
    grok = feed_fixture("grok_usage_limit.jsonl", "grok")
    assert grok.limit is not None


def test_claude_documented_spend_and_usage_limit_wording_on_a_program_error():
    # Official errors page (https://code.claude.com/docs/en/errors), Claude Code 2.1.358 also has these sentences.
    for text, kind in (
        ("You've hit your monthly spend limit · raise it at https://claude.ai/settings/usage", "other"),
        ("You've hit your individual usage limit", "other"),
        ("You've hit your usage limit", "other"),
        ("You've hit your weekly limit · resets Mon 12:00am", "weekly"),
    ):
        claude = adapters.adapter("claude")
        claude.feed(json.dumps({"type": "assistant", "is_api_error_message": True,
                                "message": {"content": [{"type": "text", "text": text}]}}))
        assert claude.limit is not None and claude.limit.kind == kind, text
        spoken = adapters.adapter("claude")
        spoken.feed(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}))
        assert spoken.limit is None, text


def test_limit_words_in_a_ticket_tool_result_or_normal_answer_do_not_count():
    words = "You've hit your session limit · resets 3pm"
    claude = adapters.adapter("claude")
    claude.feed(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": words}]}}))
    claude.feed(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": words}]}}))
    claude.feed(json.dumps({"type": "result", "is_error": False, "result": words}))
    assert claude.limit is None

    grok = adapters.adapter("grok")
    grok.feed(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": words}]}}))
    grok.feed(words)  # a normal non-JSON line is not a program error event
    assert grok.limit is None

    codex = adapters.adapter("codex")
    codex.feed(json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                                                              "text": "You've hit your usage limit."}}))
    assert codex.limit is None


def test_rate_limit_and_overloaded_are_not_this_limit():
    claude = adapters.adapter("claude")
    claude.feed(json.dumps({"type": "system", "subtype": "api_retry", "error": "rate_limit"}))
    claude.feed(json.dumps({"type": "system", "subtype": "api_retry", "error": "overloaded"}))
    claude.feed(json.dumps({"type": "assistant", "is_api_error_message": True, "error": "rate_limit",
                            "message": {"content": [{"type": "text", "text": "Rate limited, retrying"}]}}))
    claude.feed(json.dumps({"type": "rate_limit_event",
                            "rate_limit_info": {"status": "allowed_warning", "rateLimitType": "five_hour"}}))
    assert claude.limit is None
    grok = adapters.adapter("grok")
    grok.feed(json.dumps({"type": "error", "message": "You've hit the rate limit for your plan"}))
    assert grok.limit is None
    assert limits.codex_from_text("rate limit exceeded") is None


def test_unknown_reset_grows_the_wait_up_to_one_hour(monkeypatch):
    clock = fake_clock(monkeypatch)
    first = limits.record("claude", limits.UsageLimit("session", None), clock["t"])
    assert first["wait"] == limits.UNKNOWN_WAIT
    clock["t"] += limits.UNKNOWN_WAIT
    assert limits.ready_to_retry("claude", clock["t"])
    second = limits.record("claude", limits.UsageLimit("session", None), clock["t"])
    assert second["wait"] == limits.UNKNOWN_WAIT * 2
    clock["t"] += second["wait"]
    third = limits.record("claude", limits.UsageLimit("session", None), clock["t"])
    assert third["wait"] == limits.UNKNOWN_WAIT_MAX
    clock["t"] += third["wait"]
    fourth = limits.record("claude", limits.UsageLimit("session", None), clock["t"])
    assert fourth["wait"] == limits.UNKNOWN_WAIT_MAX


def test_model_only_limit_leaves_the_other_model_free():
    pause = {"kind": "other", "model": "opus", "until": RESET.timestamp()}
    assert limits.job_blocked(pause, "implement", "opus", "sonnet")
    assert not limits.job_blocked(pause, "review", "opus", "sonnet")
    assert not limits.job_blocked(pause, "merge", "opus", "sonnet")


# --- give the job back ----------------------------------------------------------------------------------------


LIMIT_AT_ONCE = """\
        emit({"type": "system", "subtype": "init", "model": "claude-test"})
        emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": %d,
              "rateLimitType": "five_hour", "isUsingOverage": False}})
        emit({"type": "assistant", "is_api_error_message": True, "error": "usage_limit_reached",
              "message": {"content": [{"type": "text", "text": "You've hit your session limit · resets 3pm"}]}})
        """ % int(RESET.timestamp())


def test_stand_in_claude_limit_at_once_gives_the_job_back(machine, monkeypatch):
    fake_clock(monkeypatch)
    api = FakeApi()
    r = runner(api, job(), LIMIT_AT_ONCE, machine)
    r.run()
    release = [c for c in api.calls if c[0] == "release"]
    assert len(release) == 1
    assert release[0][4] is True
    assert release[0][2] == "Claude's session limit was reached on box. The work so far is on the branch."
    assert "Continue the existing branch" not in release[0][2]
    pause = limits.current("claude")
    assert pause is not None and pause["kind"] == "session"
    assert r.did_work is False
    assert r.early_failure == ""


def test_limit_in_the_middle_puts_unfinished_work_on_the_branch(machine, monkeypatch):
    fake_clock(monkeypatch)
    api = FakeApi()
    body = """\
        emit(usage(4, 2, "m1"))
        open("progress.txt", "w").write("half done")
        emit({"type": "system", "subtype": "init", "model": "claude-test"})
        emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": %d,
              "rateLimitType": "five_hour", "isUsingOverage": False}})
        emit({"type": "assistant", "is_api_error_message": True, "error": "usage_limit_reached",
              "message": {"content": [{"type": "text", "text": "You've hit your session limit · resets 3pm"}]}})
        """ % int(RESET.timestamp())
    r = runner(api, job(), body, machine)
    r.run()
    remotes = machine["tmp"] / "remotes"
    shown = __import__("subprocess").check_output(
        ["git", "--git-dir", str(remotes / "acme" / "shop.git"), "show", "S-1:progress.txt"], text=True)
    assert shown == "half done"
    log = __import__("subprocess").check_output(
        ["git", "--git-dir", str(remotes / "acme" / "shop.git"), "log", "-1", "--format=%s", "S-1"], text=True)
    assert "unfinished (usage limit)" in log

    api2 = FakeApi()
    follow = """\
        assert open("progress.txt").read() == "half done"
        emit(usage(1, 1, "m2"))
        open("../reported.json", "w").write("{}")
        """
    runner(api2, job(), follow, machine).run()
    assert "release" not in api2.kinds()


def test_limit_words_in_the_brief_or_answer_do_not_pause(machine, monkeypatch):
    fake_clock(monkeypatch)
    api = FakeApi()
    body = """\
        emit({"type": "assistant", "message": {"content": [{"type": "text",
              "text": "The ticket says: You've hit your session limit · resets 3pm"}]}})
        emit({"type": "user", "message": {"content": [{"type": "tool_result",
              "content": "You've hit your session limit · resets 3pm"}]}})
        open("../reported.json", "w").write("{}")
        """
    r = runner(api, job(brief="# Ticket S-1\nYou've hit your session limit · resets 3pm\n"), body, machine)
    r.run()
    assert r.usage_limit is None
    assert limits.current("claude") is None
    assert "release" not in api.kinds()


def test_draft_limit_keeps_the_workspace_and_the_next_run_continues(machine, monkeypatch):
    fake_clock(monkeypatch)
    draft = {"run_id": "run_draft", "kind": "draft",
             "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
             "lease_expires_at": "x", "config": {}, "brief": "# Draft\n",
             "draft": {"id": 1, "requirement_ids": [], "note": ""}}
    api = FakeApi()
    body = """\
        emit(usage(4, 2, "m1"))
        open("progress.txt", "w").write("half done")
        emit({"type": "system", "subtype": "init", "model": "claude-test"})
        emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": %d,
              "rateLimitType": "five_hour", "isUsingOverage": False}})
        emit({"type": "assistant", "is_api_error_message": True, "error": "usage_limit_reached",
              "message": {"content": [{"type": "text", "text": "You've hit your session limit · resets 3pm"}]}})
        """ % int(RESET.timestamp())
    first = runner(api, draft, body, machine)
    first.run()
    assert first.kept_for_limit
    assert first.ws is not None and (first.ws.repo / "progress.txt").read_text() == "half done"
    release = [c for c in api.calls if c[0] == "release"][0]
    assert "workspace with the work so far was kept" in release[2]

    api2 = FakeApi()
    follow = """\
        assert open("progress.txt").read() == "half done"
        emit(usage(1, 1, "m2"))
        open("../reported.json", "w").write("{}")
        """
    second = runner(api2, {**draft, "run_id": "run_draft_2"}, follow, machine)
    second.run()
    assert "release" not in api2.kinds()
    assert second.ws is not None and second.ws.root == first.ws.root


def test_review_is_never_pushed_on_a_limit(machine, monkeypatch):
    fake_clock(monkeypatch)
    api = FakeApi()
    seed_pull_request(machine["tmp"] / "remotes" / "acme" / "shop.git")
    r = runner(api, review_job(), LIMIT_AT_ONCE, machine)
    r.run()
    release = [c for c in api.calls if c[0] == "release"][0]
    assert "on the branch" not in release[2]
    remotes = machine["tmp"] / "remotes"
    heads = __import__("subprocess").check_output(
        ["git", "--git-dir", str(remotes / "acme" / "shop.git"), "for-each-ref", "--format=%(refname)"], text=True)
    assert "refs/heads/S-1" not in heads or "unfinished" not in __import__("subprocess").check_output(
        ["git", "--git-dir", str(remotes / "acme" / "shop.git"), "log", "--all", "--format=%s"], text=True)


# --- wait and continue ----------------------------------------------------------------------------------------


def test_work_gives_back_one_job_waits_and_takes_a_job_after_the_reset(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    asked = []
    ran = []
    jobs = [
        {"run_id": "run_1", "kind": "implement", "ticket": {"key": "S-1"}},
        {"run_id": "run_2", "kind": "implement", "ticket": {"key": "S-2"}},
    ]

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        asked.append((clock["t"], agent, kinds, kw.get("usage_limit_until") or ""))
        if ran and clock["t"] < RESET.timestamp():
            if kinds == ["merge"]:
                return None
            return None
        return jobs.pop(0) if jobs else None

    def fake_run(self):
        ran.append(self.job["ticket"]["key"])
        if self.job["ticket"]["key"] == "S-1":
            limit = limits.UsageLimit("session", RESET.timestamp())
            self.usage_limit = limit
            limits.record(self.settings.agent, limit, clock["t"])
        else:
            self.did_work = True
            self.reported.set()

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        clock["t"] += seconds
        if "S-2" in ran:
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(jobrun.JobRunner, "run", fake_run)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    assert ran == ["S-1", "S-2"]
    assert out.output.count("Claude's session limit is reached.") == 1
    assert "It resets at" in out.output and "Continuing then." in out.output
    paused_asks = [a for a in asked if a[0] < RESET.timestamp() and a[0] > T0.timestamp()]
    assert paused_asks and all(k == ["merge"] for _, _, k, _ in paused_asks)
    assert any(until for _, _, _, until in paused_asks)


def test_work_takes_merges_during_the_pause_and_a_second_session_waits(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    asked = []
    ran = []
    merge = {"run_id": "run_m", "kind": "merge", "ticket": {"key": "S-1"}}

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        asked.append((agent, kinds))
        if kinds == ["merge"] and not ran:
            return merge
        return None

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(jobrun.JobRunner, "run", lambda self: ran.append(self.job["kind"]))
    out = run("work", "--once")
    assert out.exit_code == 0, out.output
    assert ran == ["merge"]
    assert asked[0][1] == ["merge"]

    asked.clear()
    ran.clear()

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        stop.set()
        return True

    monkeypatch.setattr(Api, "next_job",
                        lambda self, machine, agent, kinds=None, project_id=None, **kw: asked.append((agent, kinds)))
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    assert ran == []
    assert asked and asked[0][1] == ["merge"]
    assert "Claude's session limit is reached." in out.output


def test_unknown_reset_work_loop_waits_fifteen_minutes(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    limits.record("claude", limits.UsageLimit("other", None), clock["t"])
    asked = []

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        asked.append(kinds)
        return None

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        clock["t"] += seconds
        if clock["t"] >= T0.timestamp() + limits.UNKNOWN_WAIT:
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    assert "reset time is unknown" in out.output
    assert clock["waits"]
    assert all(w <= limits.PING_SECONDS for w in clock["waits"])
    assert clock["t"] >= T0.timestamp() + limits.UNKNOWN_WAIT


def test_ctrl_c_during_the_wait_exits_at_once(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    monkeypatch.setattr(Api, "next_job", lambda self, *a, **k: None)

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        stop.set()  # Ctrl-C
        return True

    monkeypatch.setattr(main, "_wait", wait)
    started = clock["t"]
    out = run("work")
    assert out.exit_code == 0, out.output
    assert clock["t"] == started  # the fake wait did not have to run out the pause
    assert clock["waits"] and clock["waits"][0] <= limits.PING_SECONDS


def test_without_when_limited_another_agent_is_never_started(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    grok = tmp_path / "bin" / "grok"
    grok.write_text("#!/bin/sh\nexit 0\n")
    grok.chmod(grok.stat().st_mode | stat.S_IXUSR)
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    agents = []

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        agents.append(agent)
        return None

    def wait(stop, seconds):
        stop.set()
        return True

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    assert agents and set(agents) == {"claude"}
    assert "Using grok" not in out.output


def test_when_limited_switches_only_when_set(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    grok = tmp_path / "bin" / "grok"
    grok.write_text("#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo grok; exit 0; fi\nexit 0\n")
    grok.chmod(grok.stat().st_mode | stat.S_IXUSR)
    config.update(when_limited="grok")
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    agents = []
    ran = []

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        agents.append(agent)
        return {"run_id": "run_g", "kind": "implement", "ticket": {"key": "S-9"}} if not ran else None

    def fake_run(self):
        ran.append(self.settings.agent)
        self.did_work = True
        self.reported.set()

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(jobrun.JobRunner, "run", fake_run)
    out = run("work", "--once")
    assert out.exit_code == 0, out.output
    assert agents == ["grok"] and ran == ["grok"]
    assert "Using grok until then." in out.output
    assert limits.current("claude") is not None  # the original agent stays paused


def test_when_limited_does_not_start_an_agent_that_is_also_paused(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    grok = tmp_path / "bin" / "grok"
    grok.write_text("#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo grok; exit 0; fi\nexit 0\n")
    grok.chmod(grok.stat().st_mode | stat.S_IXUSR)
    config.update(when_limited="grok")
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    limits.record("grok", limits.UsageLimit("other", RESET.timestamp()), clock["t"])
    agents = []

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        agents.append(agent)
        return None

    def wait(stop, seconds):
        stop.set()
        return True

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    assert agents and set(agents) == {"claude"}
    assert "Using grok" not in out.output


def test_ignore_limit_tries_now(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    asked = []
    monkeypatch.setattr(Api, "next_job",
                        lambda self, m, a, kinds=None, project_id=None, **kw: asked.append(kinds) or None)
    out = run("work", "--once", "--ignore-limit")
    assert out.exit_code == 0, out.output
    assert asked == [None]


def test_status_shows_the_pause(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    limits.record("claude", limits.UsageLimit("session", RESET.timestamp()), clock["t"])
    out = run("status")
    assert out.exit_code == 0, out.output
    assert "Claude's session limit is reached." in out.output
    assert "It resets at" in out.output
