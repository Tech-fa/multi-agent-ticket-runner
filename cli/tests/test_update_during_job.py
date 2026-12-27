"""A 426 while a job is running does not install; the job still reports; the update happens after."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from helpers import YML, approve_yml, bare_repo, fake_agent, fake_gh, trun_shim
from trun_cli import config, gh, selfupdate
from trun_cli.client import Api, UpdateRequired
from trun_cli import main as trun_main

SERVER = "https://t.example"
WHEEL = "/api/cli/trun-9.0.0-py3-none-any.whl"


def test_426_during_a_job_does_not_install_until_the_job_reports(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    bare_repo(remotes)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@e.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@e.com")):
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(gh, "gh_bin", lambda: str(bin_dir / "gh"))
    config.update(server=SERVER, agent="claude", accepted_unattended=True, sandbox="off", auto_update="on",
                  at_a_time=2, heartbeat_seconds=60, log_seconds=0.2,
                  env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"])
    approve_yml(SERVER, 3, YML)

    fake_agent(bin_dir, "claude", r"""
import time
time.sleep(1.5)
emit(usage(10, 2, "m1"))
sh("git", "add", "-A")
sh("git", "commit", "-q", "--allow-empty", "-m", "S-1: work")
sh("git", "push", "-q", "-u", "origin", "S-1")
url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
emit({"type": "result", "result": "ok"})
""")

    job = {"run_id": "run_S-1", "kind": "implement",
           "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
           "lease_expires_at": "later", "lease_seconds": 1800, "config": {},
           "brief": "# Ticket S-1\nWork in <clone>.\n",
           "ticket": {"key": "S-1", "pr_urls": [], "files": []}}

    state = {"next": 0, "reported": threading.Event(), "install_during_job": False, "installs": []}

    def projects(self):
        return [{"id": 3, "name": "Shop", "github_repo": "acme/shop"}]

    def budget(self, project_id):
        return None

    def next_job(self, *a, **k):
        state["next"] += 1
        if state["next"] == 1:
            return job
        raise UpdateRequired("9.0.0", WHEEL, "This server needs trun 9.0.0.", SERVER)

    def heartbeat(self, run_id, usage=None):
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        return {"run_id": run_id}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        state["reported"].set()
        return {"run_id": run_id, "notice": "In review."}

    def release(self, run_id, reason, usage=None, usage_limit=False):
        return {"run_id": run_id, "notice": "Released."}

    def github_token(self, run_id):
        from datetime import datetime, timedelta, timezone
        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": "ghs_APPTOKENsentinel0123456789abcdefSECRET",
                "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def file_bytes(self, url):
        return b""

    def final_usage(self, run_id, usage):
        return None

    monkeypatch.setattr(Api, "projects", projects)
    monkeypatch.setattr(Api, "budget", budget)
    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(Api, "heartbeat", heartbeat)
    monkeypatch.setattr(Api, "log", log)
    monkeypatch.setattr(Api, "report_done", report_done)
    monkeypatch.setattr(Api, "release", release)
    monkeypatch.setattr(Api, "github_token", github_token)
    monkeypatch.setattr(Api, "file_bytes", file_bytes)
    monkeypatch.setattr(Api, "final_usage", final_usage)
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)

    def installer(api, version, download, say, **kw):
        if not state["reported"].is_set():
            state["install_during_job"] = True
        state["installs"].append(version)

    monkeypatch.setattr(selfupdate, "install", installer)
    monkeypatch.setattr(sys, "argv", ["trun", "work", "--yes", "--project", "3"])

    started = time.time()
    try:
        trun_main.main()
    except SystemExit:
        pass
    assert time.time() - started < 40
    assert state["reported"].is_set(), "the job's report did not go through"
    assert state["install_during_job"] is False
    assert state["installs"] == ["9.0.0"]
