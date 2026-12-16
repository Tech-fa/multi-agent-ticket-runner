"""One job under `trun work`, against a fake API: the workspace, `requires`, the watchdog's quiet and time limits,
the decisions after the agent exits, and the cleanup of leftover processes. Git is real (a bare repository on
disk); gh and the agent are fake scripts."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from helpers import GH_TOKEN, bare_repo, fake_agent, fake_gh, trun_shim
from trun_cli import config, jobrun
from trun_cli.client import Api, ApiError


class FakeApi(Api):
    """Records calls instead of sending them. heartbeat_status makes the heartbeat fail (lease lost)."""

    def __init__(self) -> None:
        super().__init__("https://t.example", "tr_x")
        self.calls: list[tuple] = []
        self.lines: list[str] = []
        self.heartbeat_status = 0

    def heartbeat(self, run_id, usage=None):
        self.calls.append(("heartbeat", run_id, usage))
        if self.heartbeat_status:
            raise ApiError(self.heartbeat_status, "This job has ended.")
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        self.lines += [self.scrub(x) for x in lines]
        return {"run_id": run_id}

    def release(self, run_id, reason, usage=None):
        self.calls.append(("release", run_id, reason, usage))
        return {"run_id": run_id, "notice": "Released."}

    def report_need_help(self, run_id, note, usage=None):
        self.calls.append(("need_help", run_id, note, usage))
        return {"run_id": run_id}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        self.calls.append(("done", run_id, pr_urls, test_cmd, usage))
        return {"run_id": run_id, "notice": "In review."}

    def final_usage(self, run_id, usage):
        self.calls.append(("final_usage", run_id, usage))

    def file_bytes(self, url):
        return b"PNG"

    def kinds(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A bare repo as GitHub, fake gh and trun on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"), ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    return {"bin": bin_dir, "tmp": tmp_path}


def job(kind="implement", key="S-1", **extra):
    j = {"run_id": "run_" + key, "kind": kind, "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
         "lease_expires_at": "x", "lease_seconds": 1800, "config": {}, "brief": "# Ticket " + key + "\nWork in <clone>.\n",
         "ticket": {"key": key, "pr_urls": [], "files": [{"id": 9, "filename": "../mock.png", "url": "/api/files/9"}]}}
    j.update(extra)
    return j


def runner(api, j, agent_body, machine, **settings):
    fake_agent(machine["bin"], "claude", agent_body)
    s = jobrun.Settings(machine="box", agent="claude", heartbeat_seconds=settings.pop("heartbeat_seconds", 60),
                        log_seconds=0.2, **settings)
    return jobrun.JobRunner(api, j, s, threading.Event(), say=lambda _t: None)


def test_quiet_agent_is_stopped_and_released(machine):
    api = FakeApi()
    r = runner(api, job(), "emit(usage(10, 2, 'm1'))\ntime.sleep(60)\n", machine, quiet_seconds=1.0)
    started = time.time()
    r.run()
    assert time.time() - started < 20
    release = [c for c in api.calls if c[0] == "release"][0]
    assert "went quiet" in release[2] and "Continue the existing branch" in release[2]
    assert release[3]["input_tokens"] == 10  # the usage so far goes with it
    assert not list(config.work_dir().iterdir())  # the workspace is gone
    assert config.runs() == {}


def test_agent_over_the_time_limit_reports_need_help_with_the_last_lines(machine):
    api = FakeApi()
    body = "for i in range(1000):\n    print('working line', i, flush=True)\n    time.sleep(0.05)\n"
    r = runner(api, job(), body, machine, max_minutes=1.5 / 60, quiet_seconds=30)
    r.run()
    need = [c for c in api.calls if c[0] == "need_help"]
    assert need and "longer than 0 minutes" in need[0][2] and "working line" in need[0][2]
    assert "release" not in api.kinds()


def test_ticket_max_minutes_beats_the_setting(machine):
    r = runner(FakeApi(), job(ticket={"key": "S-1", "pr_urls": [], "files": [], "max_minutes": 7}), "pass\n", machine)
    assert r._max_seconds() == 7 * 60


def test_exit_without_report_and_crash_are_released(machine):
    api = FakeApi()
    runner(api, job(), "emit(usage(1, 1, 'm'))\n", machine).run()
    assert "ended without reporting" in api.calls[-1][2]
    api = FakeApi()
    runner(api, job(key="S-2"), "print('boom', file=sys.stderr)\nsys.exit(4)\n", machine).run()
    assert "exited with code 4" in api.calls[-1][2] and "boom" in api.calls[-1][2]


def test_lost_lease_stops_the_agent(machine):
    api = FakeApi()
    api.heartbeat_status = 409
    r = runner(api, job(), "while True:\n    print('x', flush=True)\n    time.sleep(0.1)\n", machine, heartbeat_seconds=0.3)
    started = time.time()
    r.run()
    assert time.time() - started < 20 and r.outcome.startswith("lost")
    assert "release" not in api.kinds()


def test_report_through_the_relay_carries_measured_usage(machine):
    api = FakeApi()
    body = """\
        emit(usage(100, 20, 'm1'))
        emit("my token is " + os.environ["GH_TOKEN"])
        assert os.environ["TMPDIR"].endswith("/tmp") and os.environ["TRUN_RUN_ID"] == "run_S-1"
        assert open("../brief.md").read().startswith("# Ticket S-1\\nWork in " + os.getcwd())
        assert os.path.isfile("../files/9-mock.png")
        assert open("../setup.txt").read().strip() == "setup-ran"
        sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
        emit({"type": "result", "result": "ok", "usage": {"input_tokens": 150, "output_tokens": 30}})
        """
    r = runner(api, job(), body, machine)
    r.run()
    done = [c for c in api.calls if c[0] == "done"][0]
    assert done[2] == ["https://github.com/acme/shop/pull/5"] and done[4]["input_tokens"] == 100  # measured, at report time
    final = [c for c in api.calls if c[0] == "final_usage"][0]
    assert final[2]["input_tokens"] == 150  # the totals after the agent exited
    assert r.outcome == "reported done" and "release" not in api.kinds()
    assert any("my token is [redacted]" in x for x in api.lines) and not any(GH_TOKEN in x for x in api.lines)


def test_missing_requirement_releases_and_skips_the_project(machine, tmp_path):
    remotes = tmp_path / "remotes2"
    bare_repo(remotes, yml="requires: [git, no-such-tool-xyz, git >= 999]\n")
    os.environ["TRUN_GIT_URL_TEMPLATE"] = "file://" + str(remotes) + "/{owner}/{name}.git"
    api = FakeApi()
    runner(api, job(), "raise SystemExit('the agent must not start')\n", machine).run()
    release = [c for c in api.calls if c[0] == "release"][0]
    assert release[2].startswith("This machine lacks: no-such-tool-xyz, git >= 999 (found ")
    assert 3 in jobrun.skipped_projects() and jobrun.skipped_projects(time.time() + 3601) == {}


def test_cleanup_stops_leftover_children_and_runs_the_config_cleanup(machine):
    api = FakeApi()
    marker = machine["tmp"] / "leftover.pid"
    body = f"""\
        p = subprocess.Popen(["sleep", "300"], start_new_session=True)  # escapes the agent's process group
        open({str(marker)!r}, "w").write(str(p.pid))
        """
    r = runner(api, job(), body, machine, keep=True)
    r.run()
    pid = int(marker.read_text())
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        pytest.fail("the leftover sleep was not stopped")
    assert (r.ws.root / "cleanup.txt").read_text().strip() == "cleanup-ran"
    assert (r.ws.root / "agent.log").is_file()  # --keep keeps the workspace


def test_ctrl_c_releases_with_stopped_by_the_user(machine):
    api = FakeApi()
    r = runner(api, job(), "while True:\n    print('x', flush=True)\n    time.sleep(0.1)\n", machine)
    t = threading.Thread(target=r.run)
    t.start()
    time.sleep(2.5)
    r.stop.set()
    t.join(30)
    assert api.calls[-1][0] == "release" and api.calls[-1][2] == "Stopped by the user"


def test_merge_job_runs_gh_pr_merge_itself(machine):
    calls = []

    class MergeApi(FakeApi):
        def report_merge(self, run_id, merged, error="", usage=None):
            calls.append((merged, error))
            return {"status": "done" if merged else "in_review"}

    j = {"run_id": "run_m", "kind": "merge", "project": {"id": 3}, "ticket": {"key": "S-1"}, "merge_method": "squash",
         "pull_requests": [{"pr_url": "https://github.com/acme/shop/pull/5", "head_sha": "abc123"}]}
    r = runner(MergeApi(), j, "raise SystemExit('no agent for merges')\n", machine)
    r.run()
    assert calls == [(True, "")] and r.outcome == "merged"
    log = (machine["tmp"] / "gh.log").read_text()
    assert '"pr", "merge", "https://github.com/acme/shop/pull/5", "--squash", "--match-head-commit", "abc123"' in log
    os.environ["FAKE_GH_MERGE_EXIT"] = "1"
    try:
        calls.clear()
        runner(MergeApi(), j, "", machine).run()
        assert calls and calls[0][0] is False
    finally:
        del os.environ["FAKE_GH_MERGE_EXIT"]


def test_workspace_containing(machine):
    from trun_cli.workspace import Workspace

    ws = Workspace.create("S-9")
    (ws.repo / "src").mkdir(parents=True)
    assert Workspace.containing(ws.repo / "src").root == ws.root
    assert Workspace.containing(Path("/")) is None
