"""The token budget in trun: `work` takes only merge jobs (no agent, no tokens) while it is reached, looking for them
and at the budget every few minutes until the reset, `next` refuses with exit code 3, `status` shows it, and a running job always finishes."""

from __future__ import annotations

import os
import stat
import threading
from datetime import datetime, timedelta, timezone

import httpx
from typer.testing import CliRunner

from trun_cli import client, config, gh, jobrun, main
from trun_cli.client import Api, BudgetReached
from trun_cli.main import app as trun_app

T0 = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
RESET = T0 + timedelta(minutes=40)
SUMMARY = "2.1M of 2.0M this week; resets Mon 00:00 Europe/Berlin"
MESSAGE = "Token budget reached: " + SUMMARY


def status(exceeded: bool, summary: str = SUMMARY, resets: datetime = RESET) -> dict:
    return {"max_tokens": 2_000_000, "period": "week", "timezone": "Europe/Berlin", "used": 2_100_000 if exceeded else 5,
            "remaining": 0 if exceeded else 1_999_995, "exceeded": exceeded, "resets_at": resets.isoformat(),
            "summary": summary, "breakdown": {"input": 1, "output": 1, "cache_read": 1, "cache_write": 1}}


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


def fake_clock(monkeypatch):
    """main._now and main._wait on a fake clock: a wait moves the clock and records how long it was."""
    clock = {"t": T0.timestamp(), "waits": []}
    monkeypatch.setattr(main, "_now", lambda: clock["t"])
    return clock


def test_work_takes_only_merges_until_the_reset(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    asked = []  # (time, kinds) of each request for a job
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(clock["t"] < RESET.timestamp()))

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        asked.append((clock["t"], kinds))
        return None

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        clock["t"] += seconds
        if asked and asked[-1][1] is None:  # the first "no job" backoff after the reset: done
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    assert out.output.count(MESSAGE) == 1 and "Only merges until then." in out.output  # once, not every time
    # Every five minutes until the reset (40 min): merges only; then everything again.
    assert clock["waits"] == [main.BACKOFF_MAX] * 8 + [main.BACKOFF_START]
    assert [k for _, k in asked] == [["merge"]] * 8 + [None]
    assert asked[-1][0] == RESET.timestamp()


def test_work_runs_a_merge_while_over_the_budget(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(True))
    asked, ran = [], []
    merge = {"run_id": "run_m", "kind": "merge", "ticket": {"key": "S-1"}}
    monkeypatch.setattr(Api, "next_job", lambda self, m, a, kinds=None, project_id=None, **kw: asked.append(kinds) or merge)
    monkeypatch.setattr(jobrun.JobRunner, "run", lambda self: ran.append(self.job["kind"]))
    out = run("work", "--once")
    assert out.exit_code == 0, out.output
    assert asked == [["merge"]] and ran == ["merge"]


def test_merges_only_keeps_the_callers_choice():
    assert main.merges_only(None) == ["merge"]
    assert main.merges_only(["review", "merge"]) == ["merge"]
    assert main.merges_only(["review"]) == []


def test_work_resumes_as_soon_as_the_budget_is_raised(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    answers = [status(True), status(False, "2.1M of 5.0M this week; resets Mon 00:00 Europe/Berlin")]
    monkeypatch.setattr(Api, "budget", lambda self, project_id: answers.pop(0) if len(answers) > 1 else answers[0])
    asked = []  # (time, kinds)
    monkeypatch.setattr(Api, "next_job",
                        lambda self, m, a, kinds=None, project_id=None, **kw: asked.append((clock["t"], kinds)))

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        clock["t"] += seconds
        if any(k is None for _, k in asked):  # asked for every kind again: done
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0, out.output
    # Merges only first; at the next look (five minutes on) the raised budget lets everything through.
    assert clock["waits"][0] == main.BACKOFF_MAX
    assert asked == [(T0.timestamp(), ["merge"]), (T0.timestamp() + main.BACKOFF_MAX, None)]


def test_work_once_with_the_budget_reached_takes_nothing(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(True))
    asked = []
    monkeypatch.setattr(Api, "next_job", lambda self, m, a, kinds=None, project_id=None, **kw: asked.append(kinds))
    out = run("work", "--once")
    assert out.exit_code == 0 and MESSAGE in out.output
    assert asked == [["merge"]]  # asked for a merge only; none waiting, so it stops


def test_work_handles_the_servers_429(tmp_path, monkeypatch):
    """The budget looked fine, but the server says it is reached (another machine spent the rest)."""
    ready(tmp_path, monkeypatch)
    clock = fake_clock(monkeypatch)
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(False))

    def next_job(self, *a, **kw):
        raise BudgetReached(MESSAGE, status(True))

    def wait(stop, seconds):
        clock["waits"].append(seconds)
        stop.set()
        return True

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work")
    assert out.exit_code == 0 and MESSAGE in out.output and clock["waits"] == [main.BACKOFF_MAX]


def test_a_running_job_finishes_when_the_budget_is_crossed(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    fake_clock(monkeypatch)
    state = {"exceeded": False, "claims": 0}
    release, done = threading.Event(), threading.Event()
    finished = {}

    class Runner:
        def __init__(self, api, job, settings, stop, say, pool=None):
            self.stop = stop

        def run(self):
            release.wait(5)  # the job runs on while trun notices the budget
            finished["stopped_by_trun"] = self.stop.is_set()
            done.set()

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        if kinds == ["merge"]:
            return None  # over the budget trun asks for merges only; none is waiting
        state["claims"] += 1
        state["exceeded"] = True  # the agent's tokens cross the budget during this job
        return {"kind": "implement", "run_id": "run_1", "ticket": {"key": "S-1"}}

    def wait(stop, seconds):
        if seconds == main.BUDGET_RECHECK or seconds > 1.0:  # the budget pause
            release.set()
            assert done.wait(5)
            stop.set()
        else:
            threading.Event().wait(0.01)
        return stop.is_set()

    monkeypatch.setattr(jobrun, "JobRunner", Runner)
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(state["exceeded"]))
    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(main, "_wait", wait)
    out = run("work", "--at-a-time", "2")
    assert out.exit_code == 0, out.output
    assert finished == {"stopped_by_trun": False}  # the job was not stopped or given back
    assert state["claims"] == 1 and out.output.count(MESSAGE) == 1  # no second job while over the budget


def test_next_refuses_with_exit_code_3(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(True))
    monkeypatch.setattr(Api, "next_job", lambda self, *a, **kw: (_ for _ in ()).throw(AssertionError("claimed")))
    out = run("next")
    assert out.exit_code == 3 and MESSAGE in out.output


def test_next_exit_code_3_from_the_servers_429(tmp_path, monkeypatch):
    """The real client: a 429 {reason: budget} becomes BudgetReached; an older server's 404 on /me/budget is no limit."""
    ready(tmp_path, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/projects/1/budget":
            return httpx.Response(404, json={"error": "Not found."})
        if request.url.path == "/api/projects":
            return httpx.Response(200, json={"projects": [{"id": 1, "name": "Test"}]})
        assert request.url.path == "/api/jobs/next"
        return httpx.Response(429, json={"error": MESSAGE, "reason": "budget", "budget": status(True)},
                              headers={"Retry-After": "60"})

    monkeypatch.setattr(client, "HTTP_FACTORY", lambda server: httpx.Client(transport=httpx.MockTransport(handler)))
    out = run("next")
    assert out.exit_code == 3 and MESSAGE in out.output


def test_status_shows_the_budget(tmp_path, monkeypatch):
    ready(tmp_path, monkeypatch)
    monkeypatch.setattr(Api, "my_runs", lambda self: [{"run_id": "r1", "project_id": 1}])
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(False, "1.2M of 2.0M this week; resets Mon 00:00 Europe/Berlin"))
    out = run("status")
    assert out.exit_code == 0
    assert "Token budget: 1.2M of 2.0M this week; resets Mon 00:00 Europe/Berlin (project 1)" in out.output
    monkeypatch.setattr(Api, "budget", lambda self, project_id: status(True))
    assert MESSAGE in run("status").output


def test_budget_pause():
    now = T0.timestamp()
    assert main.budget_pause(status(True), now) == 900.0
    assert main.budget_pause(status(True, resets=T0 + timedelta(minutes=5)), now) == 300.0
    assert main.budget_pause(status(True, resets=T0 - timedelta(minutes=5)), now) == 1.0
    assert main.budget_pause({"resets_at": "garbage"}, now) == 900.0
