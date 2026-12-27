"""RUN-109: cleanup survives "update first", leftovers of dead sessions, and `trun work` waits to update."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers import YML, approve_yml, bare_repo, fake_agent, fake_gh, git, trun_shim
from trun_cli import config, gh, jobrun, procs, selfupdate, warm
from trun_cli.client import Api, UpdateRequired
from trun_cli import main as trun_main
from trun_cli.workspace import Workspace

SERVER = "https://t.example"
WHEEL = "/api/cli/trun-9.0.0-py3-none-any.whl"
UPDATE = UpdateRequired("9.0.0", WHEEL, "This server needs trun 9.0.0.", SERVER)


def _past() -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _future() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeApi(Api):
    def __init__(self) -> None:
        super().__init__(SERVER, "tr_x")
        self.calls: list[tuple] = []
        self.refuse_after_report = False
        self.refuse_all_later = False
        self.refuse_heartbeat = False
        self.refuse_log = False
        self.refuse_usage = False
        self.refuse_session_after_report = False
        self.reported = False

    def _later(self) -> None:
        if self.refuse_all_later or (self.refuse_after_report and self.reported):
            raise UPDATE

    def heartbeat(self, run_id, usage=None):
        self.calls.append(("heartbeat", run_id))
        if self.refuse_heartbeat:
            raise UPDATE
        self._later()
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        if self.refuse_log:
            raise UPDATE
        self._later()
        return {"run_id": run_id}

    def release(self, run_id, reason, usage=None, usage_limit=False):
        self.calls.append(("release", run_id, reason))
        self._later()
        return {"run_id": run_id, "notice": "Released."}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        self.calls.append(("done", run_id, pr_urls, test_cmd))
        self.reported = True
        return {"run_id": run_id, "notice": "In review."}

    def report_review(self, run_id, outcome, merged=False, note="", usage=None):
        self.calls.append(("review", run_id, outcome, merged))
        self.reported = True
        return {"run_id": run_id, "notice": "Reviewed."}

    def final_usage(self, run_id, usage):
        self.calls.append(("final_usage", run_id, usage))
        if self.refuse_usage:
            raise UPDATE
        self._later()

    def file_bytes(self, url):
        return b""

    def github_token(self, run_id):
        self._later()
        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": "ghs_APPTOKENsentinel0123456789abcdefSECRET",
                "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def session(self):
        self.calls.append(("session",))
        self._later()
        if (self.refuse_after_report or self.refuse_session_after_report) and self.reported:
            raise UPDATE
        return {"signed_in": True, "user": {"login": "tester"}}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    config.update(env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                            "FAKE_GH_PR_AUTHOR"])
    approve_yml(SERVER, 3, YML)
    return {"bin": bin_dir, "tmp": tmp_path}


def job(kind="implement", key="S-1", **extra):
    ticket = extra.pop("ticket", {"key": key, "pr_urls": [], "files": []})
    j = {"run_id": "run_" + key, "kind": kind,
         "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
         "lease_expires_at": _future(), "lease_seconds": 1800, "config": {},
         "brief": "# Ticket " + key + "\nWork in <clone>.\n", "ticket": ticket}
    j.update(extra)
    return j


def runner(api, j, agent_body, machine, **settings):
    fake_agent(machine["bin"], "claude", agent_body)
    s = jobrun.Settings(machine="box", agent="claude", heartbeat_seconds=settings.pop("heartbeat_seconds", 60),
                        log_seconds=0.2, **settings)
    return jobrun.JobRunner(api, j, s, threading.Event(), say=lambda _t: None)


REPORT_DONE = """\
emit(usage(10, 2, "m1"))
sh("git", "add", "-A")
sh("git", "commit", "-q", "--allow-empty", "-m", "S-1: work")
sh("git", "push", "-q", "-u", "origin", "S-1")
url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
emit({"type": "result", "result": "ok"})
"""

REPORT_REVIEW = """\
emit(usage(10, 2, "m1"))
sh("trun", "report", "review", "--approved")
emit({"type": "result", "result": "ok"})
"""


def _assert_cleaned(run_id: str) -> None:
    assert config.runs() == {}
    work = config.work_dir()
    leftover = [p for p in work.iterdir() if p.is_dir()] if work.is_dir() else []
    assert leftover == []


def test_review_cleanup_finishes_when_every_later_call_says_update_first(machine, monkeypatch):
    remotes = machine["tmp"] / "remotes"
    git("--git-dir", str(remotes / "acme" / "shop.git"), "update-ref", "refs/pull/5/head", "refs/heads/main")
    monkeypatch.setenv("FAKE_GH_PR_AUTHOR", "someone")
    api = FakeApi()
    api.refuse_after_report = True
    pool = warm.Pool(jobrun.close_kept)
    lines: list[str] = []
    r = runner(api, job(kind="review", ticket={"key": "S-1", "pr_urls": ["https://github.com/acme/shop/pull/5"],
                                               "files": []}), REPORT_REVIEW, machine)
    r.pool = pool
    r.say = lines.append
    r.run()
    assert r.outcome == "reported review"
    assert any(c[0] == "review" for c in api.calls)
    assert r.update_required is not None
    assert not any("Traceback" in line for line in lines)
    _assert_cleaned(r.run_id)
    pool.close()


def test_implement_cleanup_finishes_when_every_later_call_says_update_first(machine):
    api = FakeApi()
    api.refuse_after_report = True
    r = runner(api, job(), REPORT_DONE, machine)
    r.run()
    assert r.outcome == "reported done"
    assert any(c[0] == "done" for c in api.calls)
    _assert_cleaned(r.run_id)


@pytest.mark.parametrize("flag", ["refuse_heartbeat", "refuse_log", "refuse_usage"])
def test_update_first_during_heartbeat_log_or_usage_still_cleans_up(machine, flag):
    api = FakeApi()
    setattr(api, flag, True)
    body = REPORT_DONE if flag != "refuse_heartbeat" else """\
emit(usage(10, 2, "m1"))
time.sleep(0.8)
sh("git", "add", "-A")
sh("git", "commit", "-q", "--allow-empty", "-m", "S-1: work")
sh("git", "push", "-q", "-u", "origin", "S-1")
url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
emit({"type": "result", "result": "ok"})
"""
    r = runner(api, job(), body, machine, heartbeat_seconds=0.2)
    r.run()
    assert any(c[0] == "done" for c in api.calls), api.calls
    _assert_cleaned(r.run_id)


def test_the_report_still_goes_through_when_it_was_ready_before_the_update(machine):
    api = FakeApi()
    api.refuse_after_report = True
    r = runner(api, job(), REPORT_DONE, machine)
    r.run()
    done = [c for c in api.calls if c[0] == "done"]
    assert done and done[0][3] == "npm test"
    assert r.reported.is_set()


def test_a_failing_cleanup_step_does_not_skip_the_next_ones(machine, monkeypatch):
    api = FakeApi()
    r = runner(api, job(), "pass\n", machine)

    def boom(*_a, **_k):
        raise OSError("cannot stop processes")

    monkeypatch.setattr(procs, "stop_leftovers", boom)
    lines: list[str] = []
    r.say = lines.append
    r.run()
    assert any("cleanup: processes failed" in line for line in lines)
    _assert_cleaned(r.run_id)


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def test_leftovers_of_a_dead_session_are_removed_at_start(machine):
    ws = Workspace.create("S-9")
    config.put_run("run_dead", {"mode": "work", "pid": _dead_pid(), "pid_started": "gone",
                                "key": "RUN-94", "workspace": str(ws.root), "lease_expires_at": _past()})
    lines: list[str] = []
    removed = jobrun.clear_dead_runs(lines.append)
    assert removed == ["RUN-94"]
    assert not ws.root.exists()
    assert config.runs() == {}
    assert any("Removed leftover runs: RUN-94." in line for line in lines)


def test_live_session_reused_pid_unpushed_and_unlabelled_are_left_alone(machine, tmp_path):
    live = Workspace.create("S-live")
    config.put_run("run_live", {"mode": "work", "pid": os.getpid(),
                                "pid_started": procs.process_started(os.getpid()),
                                "key": "RUN-1", "workspace": str(live.root), "lease_expires_at": _past()})
    reused = Workspace.create("S-reused")
    config.put_run("run_reused", {"mode": "work", "pid": os.getpid(), "pid_started": "not-this-start",
                                  "key": "RUN-2", "workspace": str(reused.root), "lease_expires_at": _past()})
    dirty = Workspace.create("S-dirty")
    dirty.clone("acme/shop")
    (dirty.repo / "scratch.txt").write_text("wip\n")
    config.put_run("run_dirty", {"mode": "work", "pid": _dead_pid(), "pid_started": "gone",
                                 "key": "RUN-3", "workspace": str(dirty.root), "lease_expires_at": _past()})
    kept = Workspace.create("S-keep")
    config.put_run("run_keep", {"mode": "work", "pid": _dead_pid(), "pid_started": "gone", "keep": True,
                                "key": "RUN-4", "workspace": str(kept.root), "lease_expires_at": _past()})
    log = machine["tmp"] / "docker.log"
    from helpers import executable
    executable(machine["bin"] / "docker", f"""#!/bin/sh
echo "$@" >> {log}
exit 0
""")
    lines: list[str] = []
    jobrun.clear_dead_runs(lines.append)
    assert live.root.is_dir() and "run_live" in config.runs()
    # A reused pid is not the job's process: the leftover folder may go, the live process stays.
    assert procs.pid_alive(os.getpid())
    assert dirty.root.is_dir() and "run_dirty" in config.runs()
    assert any(str(dirty.root) in line for line in lines)
    assert kept.root.is_dir() and "run_keep" in config.runs()
    if log.exists():
        assert all("trun.workspace=" in line or line.startswith("rm ") for line in log.read_text().splitlines())


def _work_ready(machine, monkeypatch):
    fake_agent(machine["bin"], "claude", "pass\n")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    monkeypatch.setattr(gh, "gh_bin", lambda: str(machine["bin"] / "gh"))
    config.update(server=SERVER, agent="claude", accepted_unattended=True, sandbox="off", auto_update="on",
                  heartbeat_seconds=60, log_seconds=0.2)
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)
    monkeypatch.setattr(selfupdate, "WAIT_SECONDS", 0.05)

    def projects(self):
        return [{"id": 3, "name": "Shop", "github_repo": "acme/shop"}]

    def budget(self, project_id):
        return None

    monkeypatch.setattr(Api, "projects", projects)
    monkeypatch.setattr(Api, "budget", budget)


def test_work_waits_for_another_session_then_updates_and_takes_a_job(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    fake_agent(machine["bin"], "claude", "pass\n")
    config.put_run("run_other", {"mode": "work", "pid": os.getpid(),
                                 "pid_started": procs.process_started(os.getpid()),
                                 "key": "RUN-99", "workspace": "", "lease_expires_at": _future()})
    state = {"next": 0, "installs": [], "said": []}

    def projects(self):
        if config.runs().get("run_other"):
            raise UPDATE
        return [{"id": 3, "name": "Shop", "github_repo": "acme/shop"}]

    def next_job(self, *a, **k):
        state["next"] += 1
        return None

    monkeypatch.setattr(Api, "projects", projects)
    monkeypatch.setattr(Api, "next_job", next_job)

    def installer(api, version, download, say, **kw):
        state["installs"].append(version)

    def installer(api, version, download, say, **kw):
        state["installs"].append(version)
        monkeypatch.setattr(Api, "projects",
                            lambda self: [{"id": 3, "name": "Shop", "github_repo": "acme/shop"}])
        trun_main.main()

    monkeypatch.setattr(selfupdate, "install", installer)
    monkeypatch.setattr(trun_main, "say", lambda text: state["said"].append(text))
    monkeypatch.setattr(sys_module(), "argv", ["trun", "work", "--yes", "--once", "--project", "3"])

    def finish():
        time.sleep(0.3)
        config.drop_run("run_other")

    threading.Thread(target=finish, daemon=True).start()
    started = time.time()
    try:
        trun_main.main()
    except SystemExit:
        pass
    assert time.time() - started < 15
    assert any("Waiting for RUN-99 in another session to finish, then updating to 9.0.0." in line
               for line in state["said"])
    assert state["installs"] == ["9.0.0"]
    assert state["next"] == 1
    log = (config.home() / "updates.log").read_text(encoding="utf-8")
    assert log.count("result=deferred") == 1
    assert not any("result=deferred" in line for line in state["said"])


def sys_module():
    import sys
    return sys


def test_dead_runs_do_not_make_work_wait(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    config.put_run("run_dead", {"mode": "work", "pid": _dead_pid(), "pid_started": "gone",
                                "key": "RUN-94", "workspace": "", "lease_expires_at": _past()})
    installs: list[str] = []

    def projects(self):
        raise UPDATE

    monkeypatch.setattr(Api, "projects", projects)
    monkeypatch.setattr(selfupdate, "install", lambda *a, **k: installs.append("9.0.0"))
    monkeypatch.setattr(sys_module(), "argv", ["trun", "work", "--yes", "--once", "--project", "3"])
    started = time.time()
    try:
        trun_main.main()
    except SystemExit:
        pass
    assert time.time() - started < 8
    assert installs == ["9.0.0"]


def test_ctrl_c_while_waiting_exits_and_changes_nothing(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    config.put_run("run_other", {"mode": "work", "pid": os.getpid(),
                                 "pid_started": procs.process_started(os.getpid()),
                                 "key": "RUN-99", "workspace": "", "lease_expires_at": _future()})
    installs: list[str] = []

    def projects(self):
        raise UPDATE

    monkeypatch.setattr(Api, "projects", projects)
    monkeypatch.setattr(selfupdate, "install", lambda *a, **k: installs.append("x"))
    monkeypatch.setattr(sys_module(), "argv", ["trun", "work", "--yes", "--once", "--project", "3"])

    def sleeper(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(selfupdate.time, "sleep", sleeper)
    with pytest.raises(SystemExit) as caught:
        trun_main.main()
    assert caught.value.code in (130, 1)
    assert installs == []
    assert "run_other" in config.runs()


def test_an_agent_command_inside_a_job_never_waits(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    config.update(server=SERVER, auto_update="on")
    config.store_token(SERVER, "tr_tok")
    ws = Workspace.create("S-1")
    (ws.root / "trun.json").write_text(
        '{"run_id": "run_S-1", "pid": 0, "mode": "work", "server": "%s", "key": "S-1", "kind": "implement"}'
        % SERVER, encoding="utf-8")
    config.put_run("run_S-1", {"mode": "work", "pid": os.getpid(),
                               "pid_started": procs.process_started(os.getpid()),
                               "server": SERVER, "key": "S-1", "kind": "implement",
                               "workspace": str(ws.root), "run_id": "run_S-1"})
    ws.repo.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("TRUN_WORKSPACE", str(ws.root))
    monkeypatch.setenv("TRUN_RUN_ID", "run_S-1")
    monkeypatch.chdir(ws.repo)
    monkeypatch.setattr(Api, "report_done", lambda *a, **k: (_ for _ in ()).throw(UPDATE))
    monkeypatch.setattr(selfupdate, "install", lambda *a, **k: (_ for _ in ()).throw(AssertionError("waited")))
    monkeypatch.setattr(sys_module(), "argv",
                        ["trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5",
                         "--test-cmd", "npm test"])
    started = time.time()
    with pytest.raises(SystemExit) as caught:
        trun_main.main()
    assert time.time() - started < 5
    assert caught.value.code == 1


def test_two_waiting_sessions_install_once(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    config.put_run("run_other", {"mode": "work", "pid": os.getpid(),
                                 "pid_started": procs.process_started(os.getpid()),
                                 "key": "RUN-99", "workspace": "", "lease_expires_at": _future()})
    installs: list[str] = []
    restarts: list[str] = []
    lock = threading.Lock()

    def installer(wheel: Path) -> None:
        with lock:
            installs.append(wheel.name)
        time.sleep(0.2)

    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)
    from trun_cli.client import Api as RealApi
    import httpx
    from test_selfupdate import WHEEL_BYTES, github_from, release_files, fake_crypto, fake_attestations

    files = release_files("9.0.0")
    monkeypatch.setattr(selfupdate, "github_get", github_from(files))
    monkeypatch.setattr(selfupdate, "verify_bundle_crypto", fake_crypto)
    monkeypatch.setattr(selfupdate, "iter_verified_attestations", fake_attestations)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == WHEEL:
            return httpx.Response(200, content=WHEEL_BYTES)
        return httpx.Response(426, json={"reason": "update", "version": "9.0.0", "download": WHEEL})

    api = RealApi(SERVER, "token", http=httpx.Client(transport=httpx.MockTransport(handler), base_url=SERVER))

    def session():
        selfupdate.wait_while_jobs_open("9.0.0", lambda _t: None, server=SERVER)
        selfupdate.install(api, "9.0.0", WHEEL, lambda _t: None, installer=installer,
                           restarter=restarts.append)

    t1 = threading.Thread(target=session)
    t2 = threading.Thread(target=session)
    t1.start()
    t2.start()
    time.sleep(0.2)
    config.drop_run("run_other")
    t1.join(10)
    t2.join(10)
    assert not t1.is_alive() and not t2.is_alive()
    assert installs == ["trun-9.0.0-py3-none-any.whl"]
    assert restarts == ["9.0.0", "9.0.0"]


def test_review_session_update_first_is_remembered_after_cleanup(machine, monkeypatch):
    """Production 426: report and usage still work; GET /api/session does not."""
    remotes = machine["tmp"] / "remotes"
    git("--git-dir", str(remotes / "acme" / "shop.git"), "update-ref", "refs/pull/5/head", "refs/heads/main")
    monkeypatch.setenv("FAKE_GH_PR_AUTHOR", "someone")
    api = FakeApi()
    api.refuse_session_after_report = True
    pool = warm.Pool(jobrun.close_kept)
    r = runner(api, job(kind="review", ticket={"key": "S-1", "pr_urls": ["https://github.com/acme/shop/pull/5"],
                                               "files": []}), REPORT_REVIEW, machine)
    r.pool = pool
    r.run()
    assert r.outcome == "reported review"
    assert r.update_required is not None
    _assert_cleaned(r.run_id)
    pool.close()


def test_work_once_updates_after_a_review_whose_session_call_says_update_first(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    remotes = machine["tmp"] / "remotes"
    git("--git-dir", str(remotes / "acme" / "shop.git"), "update-ref", "refs/pull/5/head", "refs/heads/main")
    monkeypatch.setenv("FAKE_GH_PR_AUTHOR", "someone")
    fake_agent(machine["bin"], "claude", REPORT_REVIEW)
    state = {"next": 0, "installs": []}

    def next_job(self, *a, **k):
        state["next"] += 1
        if state["next"] == 1:
            return job(kind="review", ticket={"key": "S-1", "pr_urls": ["https://github.com/acme/shop/pull/5"],
                                              "files": []})
        return None

    def session(self):
        if state["next"]:
            raise UPDATE
        return {"signed_in": True, "user": {"login": "tester"}}

    def report_review(self, run_id, outcome, merged=False, note="", usage=None):
        return {"run_id": run_id, "notice": "Reviewed."}

    def heartbeat(self, run_id, usage=None):
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        return {"run_id": run_id}

    def final_usage(self, run_id, usage):
        return None

    def github_token(self, run_id):
        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": "ghs_APPTOKENsentinel0123456789abcdefSECRET",
                "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def file_bytes(self, url):
        return b""

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(Api, "session", session)
    monkeypatch.setattr(Api, "report_review", report_review)
    monkeypatch.setattr(Api, "heartbeat", heartbeat)
    monkeypatch.setattr(Api, "log", log)
    monkeypatch.setattr(Api, "final_usage", final_usage)
    monkeypatch.setattr(Api, "github_token", github_token)
    monkeypatch.setattr(Api, "file_bytes", file_bytes)
    monkeypatch.setattr(selfupdate, "install", lambda *a, **k: state["installs"].append("9.0.0"))
    monkeypatch.setattr(sys_module(), "argv",
                        ["trun", "work", "--yes", "--once", "--reviews-only", "--project", "3"])
    try:
        trun_main.main()
    except SystemExit:
        pass
    assert state["installs"] == ["9.0.0"]
    assert config.runs() == {}


def test_unpushed_warm_workspace_is_kept_at_start(machine):
    ws = Workspace.create("S-crash")
    ws.clone("acme/shop")
    (ws.repo / "scratch.txt").write_text("wip\n")
    dead = subprocess.Popen(["true"])
    dead.wait()
    (ws.root / warm.MARKER).write_text(str(dead.pid))
    config.put_run("run_crash", {"mode": "work", "pid": dead.pid, "pid_started": "gone",
                                 "key": "RUN-94", "workspace": str(ws.root), "lease_expires_at": _past()})
    lines: list[str] = []
    jobrun.clear_dead_runs(lines.append)
    warm.remove_abandoned()
    assert ws.root.is_dir()
    assert "run_crash" in config.runs()
    assert any(str(ws.root) in line for line in lines)


def test_crashed_run_whose_lease_has_not_ended_is_left_at_start(machine):
    ws = Workspace.create("S-lease")
    dead = subprocess.Popen(["true"])
    dead.wait()
    (ws.root / warm.MARKER).write_text(str(dead.pid))
    config.put_run("run_lease", {"mode": "work", "pid": dead.pid, "pid_started": "gone",
                                 "key": "RUN-55", "workspace": str(ws.root), "lease_expires_at": _future()})
    jobrun.clear_dead_runs(lambda _t: None)
    warm.remove_abandoned()
    assert ws.root.is_dir()
    assert "run_lease" in config.runs()


def test_expired_interactive_run_does_not_block_an_update(machine):
    config.put_run("run_next", {"mode": "interactive", "key": "RUN-77", "workspace": "",
                                "lease_expires_at": _past()})
    assert selfupdate.open_jobs() == []
    assert selfupdate.job_is_open() is False


def test_other_commands_name_the_open_job_and_do_not_wait(machine, monkeypatch):
    _work_ready(machine, monkeypatch)
    config.put_run("run_other", {"mode": "work", "pid": os.getpid(),
                                 "pid_started": procs.process_started(os.getpid()) or "live",
                                 "key": "RUN-99", "workspace": "", "lease_expires_at": _future()})
    monkeypatch.setattr(Api, "projects", lambda self: (_ for _ in ()).throw(UPDATE))
    monkeypatch.setattr(selfupdate, "install", lambda *a, **k: (_ for _ in ()).throw(AssertionError("installed")))
    monkeypatch.setattr(selfupdate, "wait_while_jobs_open",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("waited")))
    monkeypatch.setattr(sys_module(), "argv", ["trun", "next", "--project", "3"])
    started = time.time()
    with pytest.raises(SystemExit) as caught:
        trun_main.main()
    assert time.time() - started < 5
    assert caught.value.code == 1
    assert "run_other" in config.runs()
