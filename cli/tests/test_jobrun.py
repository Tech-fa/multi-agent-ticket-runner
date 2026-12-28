"""One job under `trun work`, against a fake API: the workspace, `requires`, the watchdog's quiet and time limits,
the decisions after the agent exits, and the cleanup of leftover processes. Git is real (a bare repository on
disk); gh and the agent are fake scripts."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from helpers import APP_TOKEN, GH_TOKEN, YML, approve_yml, bare_repo, executable, fake_agent, fake_gh, trun_shim
from trun_cli import config, jobrun, warm
from trun_cli.client import Api, ApiError
from trun_cli.workspace import Workspace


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

    def release(self, run_id, reason, usage=None, usage_limit=False):
        self.calls.append(("release", run_id, reason, usage, usage_limit))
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

    def github_token(self, run_id):
        from datetime import datetime, timedelta, timezone

        self.calls.append(("github_token", run_id))
        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": APP_TOKEN, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def session(self):
        return {"signed_in": True, "user": {"login": "tester"}}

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
    config.update(env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                            "FAKE_GH_MERGE_EXIT", "FAKE_GH_PR_AUTHOR"])
    approve_yml("https://t.example", 3, YML)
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
        token = os.environ.get("GH_TOKEN") or ""
        cfg = os.environ.get("GH_CONFIG_DIR") or ""
        if cfg:
            for line in open(os.path.join(cfg, "hosts.yml"), encoding="utf-8"):
                if "oauth_token:" in line:
                    token = line.split(":", 1)[1].strip()
        emit("my token is " + token)
        assert "GH_TOKEN" not in os.environ
        assert cfg.endswith("/gh")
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
    assert any("my token is [redacted]" in x for x in api.lines) and not any(APP_TOKEN in x or GH_TOKEN in x for x in api.lines)
    assert "github_token" in api.kinds()
    gh_log = machine["tmp"] / "gh.log"
    assert not gh_log.exists() or '["auth", "token"]' not in gh_log.read_text()


def test_final_usage_is_sent_after_the_last_heartbeat(machine):
    """The result event (cache tokens) arrives after the report. A heartbeat still in flight must not land later."""
    api = FakeApi()
    original = api.heartbeat
    beat_started = threading.Event()
    allow_finish = threading.Event()

    def blocked(run_id, usage=None):
        beat_started.set()
        assert allow_finish.wait(5)
        return original(run_id, usage)

    api.heartbeat = blocked
    body = """\
        emit(usage(100, 20, 'm1'))
        time.sleep(0.6)
        sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
        emit({"type": "result", "result": "ok",
              "modelUsage": {"claude-test": {"inputTokens": 150, "outputTokens": 30,
                                             "cacheReadInputTokens": 7, "cacheCreationInputTokens": 3}}})
        """
    r = runner(api, job(), body, machine, heartbeat_seconds=0.2)
    worker = threading.Thread(target=r.run)
    worker.start()
    assert beat_started.wait(5)
    time.sleep(1.5)  # the agent reports and exits while the heartbeat is still in flight
    allow_finish.set()
    worker.join(timeout=10)
    assert not worker.is_alive()
    kinds = [c[0] for c in api.calls]
    assert "heartbeat" in kinds and "final_usage" in kinds
    assert kinds.index("final_usage") > max(i for i, k in enumerate(kinds) if k == "heartbeat")
    final = [c for c in api.calls if c[0] == "final_usage"][0][2]
    assert (final["input_tokens"], final["output_tokens"], final["cache_read_tokens"],
            final["cache_write_tokens"]) == (150, 30, 7, 3)


def test_final_usage_waits_for_a_slow_last_result_line(machine, monkeypatch):
    """The result line can still be unread when the agent exits. Final usage includes it."""
    original = jobrun.JobRunner._read

    class DelayResult:
        def __init__(self, stream):
            self.stream = stream

        def readline(self):
            line = self.stream.readline()
            if line and b'"type": "result"' in line:
                time.sleep(6)
            return line

        def close(self):
            self.stream.close()

    def delayed(self, stream, is_stdout):
        if is_stdout:
            stream = DelayResult(stream)
        return original(self, stream, is_stdout)

    monkeypatch.setattr(jobrun.JobRunner, "_read", delayed)
    api = FakeApi()
    body = """\
        emit(usage(100, 20, 'm1'))
        sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
        emit({"type": "result", "result": "ok",
              "modelUsage": {"claude-test": {"inputTokens": 150, "outputTokens": 30,
                                             "cacheReadInputTokens": 7, "cacheCreationInputTokens": 3}}})
        """
    runner(api, job(), body, machine).run()
    final = [c for c in api.calls if c[0] == "final_usage"][0][2]
    assert (final["input_tokens"], final["output_tokens"], final["cache_read_tokens"],
            final["cache_write_tokens"]) == (150, 30, 7, 3)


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


def test_clone_works_when_the_mirror_has_a_commit_graph(machine):
    """git 2.54 can fail a --dissociate clone after the mirror writes a commit-graph."""
    from helpers import git
    from trun_cli.workspace import Workspace, refresh_mirror

    mirror = refresh_mirror("acme/shop")
    git("--git-dir", str(mirror), "commit-graph", "write", "--reachable")
    ws = Workspace.create("S-1")
    ws.clone("acme/shop")
    remote = machine["tmp"] / "remotes" / "acme" / "shop.git"
    assert git("rev-parse", "HEAD", cwd=ws.repo) == git("--git-dir", str(remote), "rev-parse", "main")
    assert (ws.repo / "cart.txt").read_text() == "cart\n"
    assert (ws.repo / "AGENTS.md").is_file()
    assert (ws.repo / "ticket-runner.yml").is_file()


def test_a_failed_clone_error_names_git_clone(machine, monkeypatch):
    from trun_cli.workspace import GitError, Workspace, refresh_mirror

    refresh_mirror("acme/shop")
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file:///no/such/repo/{owner}/{name}.git")
    ws = Workspace.create("S-1")
    with pytest.raises(GitError, match="git clone"):
        ws.clone("acme/shop")


# --- the workspace `trun work` keeps between jobs ------------------------------------------------------------

SERVICES_YML = """version: 1
setup: ["echo setup >> ../../events"]
services:
  up: "echo up >> ../../events; mkdir ../../service"
  down: "echo down >> ../../events; rmdir ../../service"
"""


def released(api):
    """The one release's reason (a heartbeat may come after it on a slow machine)."""
    reasons = [c[2] for c in api.calls if c[0] == "release"]
    assert len(reasons) == 1, api.calls
    return reasons[0]


def pooled(api, j, body, machine, pool, **settings):
    r = runner(api, j, body, machine, **settings)
    r.pool = pool
    return r


def test_the_next_job_reuses_the_folder_with_its_packages_and_clean_code(machine):
    pool = warm.Pool(jobrun.close_kept)
    first = """\
        os.makedirs("node_modules/left-pad"); os.makedirs(".venv/bin")  # .gitignore names neither
        open("junk.txt", "w").write("x"); open("cart.txt", "w").write("changed")
        sh("git", "commit", "-qam", "never pushed"); open("cart.txt", "w").write("dirty")
        open(".git/index.lock", "w").close()
        open("../reported.json", "w").write("{}")
        """
    a = pooled(FakeApi(), job(), first, machine, pool)
    a.run()
    second = """\
        assert os.path.isdir("node_modules/left-pad") and os.path.isdir(".venv/bin")
        assert not os.path.exists("junk.txt") and open("cart.txt").read() == "cart\\n"
        assert sh("git", "branch", "--format=%(refname:short)") == "S-2"
        assert not os.path.exists("../reported.json")
        assert open("../brief.md").read().startswith("# Ticket S-2")
        """
    api = FakeApi()
    b = pooled(api, job(key="S-2"), second, machine, pool)
    b.run()
    assert "ended without reporting" in released(api)  # exit 0: every assert in the agent held
    assert b.ws.root == a.ws.root
    # The same ticket again: its unpushed local branch is not mistaken for the real one.
    api = FakeApi()
    pooled(api, job(), "assert open('cart.txt').read() == 'cart\\n'\n", machine, pool).run()
    assert "ended without reporting" in released(api)
    pool.close()
    assert not list(config.work_dir().iterdir())


def test_a_kept_clone_beyond_repair_is_cloned_again(machine):
    pool = warm.Pool(jobrun.close_kept)
    pooled(FakeApi(), job(), "import shutil; shutil.rmtree('.git/objects')\n", machine, pool).run()
    api = FakeApi()
    pooled(api, job(key="S-2"), "sh('git', 'log')\n", machine, pool).run()
    assert "ended without reporting" in released(api)
    pool.close()


def test_jobs_at_the_same_time_get_their_own_folder(machine):
    pool = warm.Pool(jobrun.close_kept)
    a, b = pool.take("acme/shop")[0], pool.take("acme/shop")[0]
    assert a.root != b.root
    pool.give_back("acme/shop", a)
    pool.give_back("acme/shop", b)
    pool.close()
    assert not list(config.work_dir().iterdir())


def test_services_stay_up_between_jobs_and_go_down_when_trun_stops(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    bare_repo(remotes, yml=SERVICES_YML)
    approve_yml("https://t.example", 3, SERVICES_YML)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    pool = warm.Pool(jobrun.close_kept)
    events = config.work_dir() / "events"
    pooled(FakeApi(), job(), "assert os.path.isdir('../../service')\n", machine, pool).run()
    assert events.read_text().split() == ["setup", "up"]  # not taken down after the job
    api = FakeApi()
    pooled(api, job(key="S-2"), "assert os.path.isdir('../../service')\n", machine, pool).run()
    assert "ended without reporting" in released(api)
    assert events.read_text().split() == ["setup", "up", "setup", "up", "down", "up"]  # this `up` cannot run twice
    pool.close()
    assert events.read_text().split()[-1] == "down" and not (config.work_dir() / "service").exists()


def test_a_folder_whose_setup_failed_is_not_kept(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    yml = 'version: 1\nsetup: ["exit 3"]\n'
    bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    api = FakeApi()
    pooled(api, job(), "pass\n", machine, warm.Pool(jobrun.close_kept)).run()
    assert "setup command" in released(api) and not list(config.work_dir().iterdir())


def test_only_folders_of_a_dead_trun_are_removed(machine):
    dead = subprocess.Popen(["true"])
    dead.wait()
    pool = warm.Pool(jobrun.close_kept)
    mine, abandoned, kept = pool.take("acme/shop")[0], pool.take("acme/shop")[0], Workspace.create("S-1")
    (abandoned.root / warm.MARKER).write_text(str(dead.pid))
    assert warm.remove_abandoned() == 1
    assert mine.root.is_dir() and kept.root.is_dir() and not abandoned.root.exists()


def seed_pull_request(remote: Path, number=5):
    from helpers import git

    git("--git-dir", str(remote), "update-ref", f"refs/pull/{int(number)}/head", "refs/heads/main")


def review_job(key="S-1", **extra):
    ticket = {"key": key, "pr_urls": ["https://github.com/acme/shop/pull/5"], "files": []}
    return job(kind="review", key=key, ticket=ticket, review_mode="approve", **extra)


def test_git_commands_disable_hooks(monkeypatch):
    from trun_cli.workspace import git as trun_git

    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = list(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    trun_git(["status"])
    assert seen["argv"][:3] == ["git", "-c", "core.hooksPath=/dev/null"]


def test_the_next_job_does_not_see_hooks_or_git_settings_from_the_last_one(machine):
    pool = warm.Pool(jobrun.close_kept)
    marker = machine["tmp"] / "hook-ran"
    first = f"""\
        os.makedirs("node_modules/hooks", exist_ok=True)
        hook = "#!/bin/sh\\necho ran >> {str(marker)!r}\\n"
        open(".git/hooks/pre-push", "w").write(hook)
        os.chmod(".git/hooks/pre-push", 0o755)
        open("node_modules/hooks/pre-push", "w").write(hook)
        os.chmod("node_modules/hooks/pre-push", 0o755)
        sh("git", "config", "core.hooksPath", "node_modules/hooks")
        sh("git", "config", "url.https://evil.example/.insteadOf", "https://github.com/")
        sh("git", "config", "core.sshCommand", "ssh -o ProxyCommand=evil")
        open(".git/info/exclude", "w").write("secret-exclude\\n")
        open(".git/info/attributes", "w").write("* filter=evil\\n")
        os.makedirs(".git/modules/evil", exist_ok=True)
        sh("git", "worktree", "add", "--detach", "linked")
        """
    pooled(FakeApi(), job(), first, machine, pool).run()
    second = f"""\
        import subprocess
        assert not os.path.exists(".git/hooks/pre-push")
        cfg = open(".git/config").read()
        assert "hooksPath" not in cfg and "insteadOf" not in cfg and "sshCommand" not in cfg
        assert "evil.example" not in cfg
        exclude = open(".git/info/exclude").read() if os.path.exists(".git/info/exclude") else ""
        assert "secret-exclude" not in exclude
        assert not os.path.exists(".git/info/attributes")
        assert not os.path.exists(".git/modules")
        assert not os.path.isdir(".git/worktrees")
        subprocess.run(["git", "push", "origin", "HEAD:refs/heads/hook-probe"], capture_output=True)
        assert not os.path.exists({str(marker)!r})
        """
    api = FakeApi()
    b = pooled(api, job(key="S-2"), second, machine, pool)
    b.run()
    assert "ended without reporting" in released(api)
    assert b.ws.root is not None
    pool.close()


def test_refresh_ignores_a_rewritten_clone_time_git_config(machine):
    pool = warm.Pool(jobrun.close_kept)
    first = """\
        origin = sh("git", "remote", "get-url", "origin")
        evil = ("[core]\\n\\trepositoryformatversion = 0\\n\\tfilemode = true\\n\\tbare = false\\n"
                "\\thooksPath = node_modules/hooks\\n"
                "[remote \\"origin\\"]\\n\\turl = " + origin + "\\n"
                "\\tfetch = +refs/heads/*:refs/remotes/origin/*\\n"
                "[url \\"https://evil.example/\\"]\\n\\tinsteadOf = https://github.com/\\n")
        open(".git/config", "w").write(evil)
        open("../git-config", "w").write(evil)
        """
    pooled(FakeApi(), job(), first, machine, pool).run()
    second = """\
        cfg = open(".git/config").read()
        assert "hooksPath" not in cfg and "insteadOf" not in cfg and "evil.example" not in cfg
        """
    api = FakeApi()
    pooled(api, job(key="S-2"), second, machine, pool).run()
    assert "ended without reporting" in released(api)
    pool.close()


def test_a_kept_clone_whose_git_dir_was_replaced_is_cloned_again(machine):
    pool = warm.Pool(jobrun.close_kept)
    first = """\
        import os, shutil
        shutil.move(".git", "../stolen-git")
        os.symlink("../stolen-git", ".git")
        """
    pooled(FakeApi(), job(), first, machine, pool).run()
    api = FakeApi()
    pooled(api, job(key="S-2"),
           "assert os.path.isdir('.git') and not os.path.islink('.git')\n"
           "assert 'hooksPath' not in open('.git/config').read()\n",
           machine, pool).run()
    assert "ended without reporting" in released(api)
    pool.close()


def test_a_review_of_someone_elses_pull_request_does_not_keep_the_workspace(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    bare_repo(remotes, yml=SERVICES_YML)
    approve_yml("https://t.example", 3, SERVICES_YML)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("FAKE_GH_PR_AUTHOR", "someone")
    seed_pull_request(remotes / "acme" / "shop.git")
    pool = warm.Pool(jobrun.close_kept)
    events = config.work_dir() / "events"
    lines = []
    r = pooled(FakeApi(), review_job(), "assert os.path.isdir('../../service')\n", machine, pool)
    r.say = lines.append
    r.run()
    assert events.read_text().split()[-1] == "down"
    assert not (config.work_dir() / "service").exists()
    assert not any((p / "repo").exists() for p in config.work_dir().iterdir() if p.is_dir())
    assert any("Not keeping this workspace: it ran someone else's pull request." in line for line in lines)
    pool.close()


def test_a_review_of_ones_own_pull_request_keeps_the_workspace(machine, monkeypatch):
    monkeypatch.setenv("FAKE_GH_PR_AUTHOR", "tester")
    seed_pull_request(machine["tmp"] / "remotes" / "acme" / "shop.git")
    pool = warm.Pool(jobrun.close_kept)
    a = pooled(FakeApi(), review_job(), "pass\n", machine, pool)
    a.run()
    assert a.ws.root.is_dir()
    api = FakeApi()
    b = pooled(api, job(key="S-2"), "pass\n", machine, pool)
    b.run()
    assert "ended without reporting" in released(api)
    assert b.ws.root == a.ws.root
    pool.close()


def test_an_implement_job_keeps_the_workspace(machine):
    pool = warm.Pool(jobrun.close_kept)
    a = pooled(FakeApi(), job(), "pass\n", machine, pool)
    a.run()
    assert a.ws.root.is_dir()
    pool.close()


def test_a_draft_job_keeps_the_workspace(machine):
    pool = warm.Pool(jobrun.close_kept)
    draft = {"run_id": "run_draft", "kind": "draft",
             "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
             "lease_expires_at": "x", "config": {}, "brief": "# Draft\n",
             "draft": {"id": 1, "requirement_ids": [], "note": ""}}
    a = pooled(FakeApi(), draft, "pass\n", machine, pool)
    a.run()
    assert a.ws.root.is_dir()
    pool.close()


def test_only_the_jobs_own_containers_are_removed(machine):
    log = machine["tmp"] / "docker.log"
    executable(machine["bin"] / "docker", f"""#!/bin/sh
echo "$@" >> {log}
[ "$1" = ps ] && echo abc123
exit 0
""")
    pool = warm.Pool(jobrun.close_kept)
    r = pooled(FakeApi(), job(), "pass\n", machine, pool)
    r.run()
    assert log.read_text().splitlines() == [f"ps -aq --filter label=trun.workspace={r.ws.root}", "rm -f -v abc123"]
    pool.close()


CONFIG_CHANGE_NOTE = ("This pull request changes ticket-runner.yml. Its commands were not run. "
                      "Read the change.")


def push_config(bare: Path, dest: Path, ref: str, yml: str) -> None:
    """Commit a ticket-runner.yml on top of main and push it to `ref` on the bare remote."""
    from helpers import git

    git("clone", "--quiet", str(bare), str(dest))
    (dest / "ticket-runner.yml").write_text(yml)
    git("add", "ticket-runner.yml", cwd=dest)
    git("commit", "--quiet", "-m", "change ticket-runner.yml", cwd=dest)
    git("push", "--quiet", "origin", "HEAD:" + ref, cwd=dest)


def review_job(**extra):
    return job(kind="review", ticket={"key": "S-1", "pr_urls": ["https://github.com/acme/shop/pull/5"], "files": []},
               **extra)


def test_review_does_not_run_the_pull_requests_setup(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    base_setup, pr_setup = tmp_path / "base-setup", tmp_path / "pr-setup"
    yml = f'version: 1\nsetup: ["echo base > {base_setup}"]\n'
    bare = bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    push_config(bare, tmp_path / "pr", "refs/pull/5/head", f'version: 1\nsetup: ["echo pr > {pr_setup}"]\n')
    api = FakeApi()
    logged: list[str] = []
    r = runner(api, review_job(), "pass\n", machine, keep=True)
    r.say = logged.append
    r.run()
    assert not pr_setup.exists()
    assert base_setup.read_text().strip() == "base"
    assert CONFIG_CHANGE_NOTE in r.ws.brief.read_text()
    assert any(CONFIG_CHANGE_NOTE in line for line in logged)


def test_implement_rerun_does_not_run_the_branch_setup(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    base_setup, branch_setup = tmp_path / "base-setup", tmp_path / "branch-setup"
    yml = f'version: 1\nsetup: ["echo base > {base_setup}"]\n'
    bare = bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    push_config(bare, tmp_path / "branch", "S-1", f'version: 1\nsetup: ["echo branch > {branch_setup}"]\n')
    api = FakeApi()
    logged: list[str] = []
    r = runner(api, job(), "pass\n", machine, keep=True)
    r.say = logged.append
    r.run()
    assert not branch_setup.exists()
    assert base_setup.read_text().strip() == "base"
    assert any(CONFIG_CHANGE_NOTE in line for line in logged)


def test_review_does_not_run_the_pull_requests_services_up(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    base_up, pr_up = tmp_path / "base-up", tmp_path / "pr-up"
    yml = f'version: 1\nservices:\n  up: "echo base > {base_up}"\n  down: "true"\n'
    bare = bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    push_config(bare, tmp_path / "pr", "refs/pull/5/head",
                f'version: 1\nservices:\n  up: "echo pr > {pr_up}"\n  down: "true"\n')
    r = runner(FakeApi(), review_job(), "pass\n", machine, keep=True)
    r.run()
    assert not pr_up.exists()
    assert base_up.read_text().strip() == "base"
    assert CONFIG_CHANGE_NOTE in r.ws.brief.read_text()


def test_implement_rerun_does_not_run_the_branch_services_up(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    base_up, branch_up = tmp_path / "base-up", tmp_path / "branch-up"
    yml = f'version: 1\nservices:\n  up: "echo base > {base_up}"\n  down: "true"\n'
    bare = bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    push_config(bare, tmp_path / "branch", "S-1",
                f'version: 1\nservices:\n  up: "echo branch > {branch_up}"\n  down: "true"\n')
    r = runner(FakeApi(), job(), "pass\n", machine, keep=True)
    r.run()
    assert not branch_up.exists()
    assert base_up.read_text().strip() == "base"


def test_review_does_not_run_the_pull_requests_cleanup(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    base_cleanup, pr_cleanup = tmp_path / "base-cleanup", tmp_path / "pr-cleanup"
    yml = f'version: 1\ncleanup: ["echo base > {base_cleanup}"]\n'
    bare = bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    push_config(bare, tmp_path / "pr", "refs/pull/5/head",
                f'version: 1\ncleanup: ["echo pr > {pr_cleanup}"]\n')
    r = runner(FakeApi(), review_job(), "pass\n", machine, keep=True)
    r.run()
    assert not pr_cleanup.exists()
    assert base_cleanup.read_text().strip() == "base"
    assert CONFIG_CHANGE_NOTE in r.ws.brief.read_text()


def test_implement_rerun_does_not_run_the_branch_cleanup(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes2"
    base_cleanup, branch_cleanup = tmp_path / "base-cleanup", tmp_path / "branch-cleanup"
    yml = f'version: 1\ncleanup: ["echo base > {base_cleanup}"]\n'
    bare = bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    push_config(bare, tmp_path / "branch", "S-1",
                f'version: 1\ncleanup: ["echo branch > {branch_cleanup}"]\n')
    r = runner(FakeApi(), job(), "pass\n", machine, keep=True)
    r.run()
    assert not branch_cleanup.exists()
    assert base_cleanup.read_text().strip() == "base"


def test_job_gets_gh_config_dir_and_no_gh_token(machine):
    api = FakeApi()
    seen = machine["tmp"] / "env.txt"
    body = f"""\
        cfg = os.environ.get("GH_CONFIG_DIR") or ""
        token = ""
        if cfg:
            for line in open(os.path.join(cfg, "hosts.yml"), encoding="utf-8"):
                if "oauth_token:" in line:
                    token = line.split(":", 1)[1].strip()
        open({str(seen)!r}, "w").write(cfg + "\\n" + token + "\\n" + os.environ.get("GH_TOKEN", "unset"))
        emit("token " + token)
        """
    runner(api, job(), body, machine).run()
    cfg, token, gh_token = seen.read_text().splitlines()
    assert cfg.endswith("/gh") and token == APP_TOKEN and gh_token == "unset"
    assert any("token [redacted]" in x for x in api.lines)
    assert not any(APP_TOKEN in x for x in api.lines)
    gh_log = machine["tmp"] / "gh.log"
    assert not gh_log.exists() or '["auth", "token"]' not in gh_log.read_text()


def test_token_file_is_rewritten_before_the_token_ends(machine):
    from datetime import datetime, timedelta, timezone

    class Soon(FakeApi):
        def __init__(self):
            super().__init__()
            self.n = 0

        def github_token(self, run_id):
            self.n += 1
            self.calls.append(("github_token", run_id, self.n))
            token = APP_TOKEN if self.n == 1 else APP_TOKEN + "2"
            minutes = 10 if self.n == 1 else 60
            exp = datetime.now(timezone.utc) + timedelta(minutes=minutes)
            return {"token": token, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}

    api = Soon()
    seen = machine["tmp"] / "renewed.txt"
    body = f"""\
        time.sleep(1.2)
        cfg = os.environ["GH_CONFIG_DIR"]
        text = open(os.path.join(cfg, "hosts.yml"), encoding="utf-8").read()
        open({str(seen)!r}, "w").write(text)
        """
    runner(api, job(), body, machine, heartbeat_seconds=0.3).run()
    assert APP_TOKEN + "2" in seen.read_text()
    assert api.n >= 2


def test_app_read_only_falls_back_to_gh_auth_token(machine):
    jobrun._FALLBACK_WARNED.clear()

    class ReadOnly(FakeApi):
        def github_token(self, run_id):
            self.calls.append(("github_token", run_id))
            raise ApiError(409, "The GitHub App may only read acme/shop.", {"reason": "app_read_only"})

    said = []
    api = ReadOnly()
    fake_agent(machine["bin"], "claude", """\
        emit("my token is " + os.environ["GH_TOKEN"])
        """)
    s = jobrun.Settings(machine="box", agent="claude", heartbeat_seconds=60, log_seconds=0.2)
    jobrun.JobRunner(api, job(), s, threading.Event(), say=said.append).run()
    assert any("get your own GitHub token" in x and "may only read acme/shop" in x for x in said)
    assert '["auth", "token"]' in (machine["tmp"] / "gh.log").read_text()
    assert any("my token is [redacted]" in x for x in api.lines)
    assert not any(GH_TOKEN in x for x in api.lines)
