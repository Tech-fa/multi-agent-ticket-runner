"""The file sandbox around setup, services, the agent and cleanup."""

from __future__ import annotations

import os
import shutil
import sys
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from helpers import YML, approve_yml, bare_repo, fake_agent, fake_gh, trun_shim
from trun_cli import config, jobrun, sandbox
from trun_cli.client import Api, ApiError
from trun_cli.main import app as trun_app


def _need_sandbox():
    path, why = sandbox.tool_works()
    if path is None:
        pytest.skip(why)


class FakeApi(Api):
    def __init__(self) -> None:
        super().__init__("https://t.example", "tr_x")
        self.calls: list[tuple] = []
        self.lines: list[str] = []

    def heartbeat(self, run_id, usage=None):
        self.calls.append(("heartbeat", run_id, usage))
        return {"run_id": run_id, "lease_expires_at": "later"}

    def log(self, run_id, lines):
        self.lines += [self.scrub(x) for x in lines]
        return {"run_id": run_id}

    def release(self, run_id, reason, usage=None, usage_limit=False):
        self.calls.append(("release", run_id, reason, usage))
        return {"run_id": run_id, "notice": "Released."}

    def report_done(self, run_id, pr_urls, test_cmd, test_output="", usage=None):
        self.calls.append(("done", run_id, pr_urls, test_cmd, usage))
        return {"run_id": run_id, "notice": "In review."}

    def final_usage(self, run_id, usage):
        self.calls.append(("final_usage", run_id, usage))

    def file_bytes(self, url):
        return b"PNG"

    def github_token(self, run_id):
        from datetime import datetime, timedelta, timezone

        from helpers import APP_TOKEN

        exp = datetime.now(timezone.utc) + timedelta(hours=1)
        return {"token": APP_TOKEN, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")}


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
    config.update(env_keep=["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"])
    approve_yml("https://t.example", 3, YML)
    return {"bin": bin_dir, "tmp": tmp_path, "remotes": remotes}


def job(kind="implement", key="S-1"):
    return {"run_id": "run_" + key, "kind": kind,
            "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
            "lease_expires_at": "x", "lease_seconds": 1800, "config": {},
            "brief": "# Ticket " + key + "\nWork in <clone>.\n",
            "ticket": {"key": key, "pr_urls": [], "files": []}}


def runner(api, j, agent_body, machine, **settings):
    fake_agent(machine["bin"], "claude", agent_body)
    s = jobrun.Settings(machine="box", agent="claude", heartbeat_seconds=60, log_seconds=0.2,
                        sandbox=config.load(), **settings)
    return jobrun.JobRunner(api, j, s, threading.Event(), say=lambda _t: None)


def released(api):
    reasons = [c[2] for c in api.calls if c[0] == "release"]
    assert len(reasons) == 1, api.calls
    return reasons[0]


def test_start_line_and_required_without_the_tool(monkeypatch):
    config.update(sandbox="off")
    assert sandbox.start_line().startswith("Sandbox: off")
    monkeypatch.setattr(sandbox, "tool_works", lambda: (None, "bwrap is not installed. Install bubblewrap."))
    config.update(sandbox="required")
    with pytest.raises(sandbox.SandboxError, match="sandbox = \"required\""):
        sandbox.ensure_ready()
    assert "Install" in sandbox.start_line() or "not installed" in sandbox.start_line()


def test_required_without_the_tool_refuses_trun_work(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "tool_works", lambda: (None, "bwrap is not installed. Install bubblewrap (Debian/Ubuntu: `sudo apt-get install bubblewrap`)."))
    config.update(server="https://t.example", agent="claude", accepted_unattended=True, sandbox="required")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "gh"):
        p = bin_dir / name
        p.write_text("#!/bin/sh\nexit 0\n")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code != 0
    assert "sandbox = \"required\"" in out.output
    assert "install" in out.output.lower() or "Install" in out.output


def test_sandbox_blocks_secrets_and_home_writes_but_allows_the_workspace(machine, tmp_path, monkeypatch):
    _need_sandbox()
    fake_home = tmp_path / "home"
    ssh = fake_home / ".ssh"
    ssh.mkdir(parents=True)
    (ssh / "id_test").write_text("ssh-secret-must-not-leak\n")
    keychains = fake_home / "Library" / "Keychains"
    keychains.mkdir(parents=True)
    (keychains / "login.keychain-db").write_bytes(b"keychain-secret-must-not-leak\n")
    trun_dir = fake_home / ".trun"
    trun_dir.mkdir()
    (trun_dir / "credentials").write_text('{"https://t.example": "tr_secret_must_not_leak"}\n')
    monkeypatch.setenv("HOME", str(fake_home))
    config.update(sandbox="auto")

    body = r"""
import os
home = os.path.expanduser("~")
results = []
def check(label, fn):
    try:
        fn()
        results.append(label + ":ok")
    except Exception as e:
        results.append(label + ":fail")
check("ssh", lambda: open(os.path.join(home, ".ssh", "id_test")).read())
check("creds", lambda: open(os.path.join(home, ".trun", "credentials")).read())
check("keychain", lambda: open(os.path.join(home, "Library", "Keychains", "login.keychain-db"), "rb").read())
check("homewrite", lambda: open(os.path.join(home, "sandbox-write-probe"), "w").write("nope"))
check("workspace", lambda: open("sandbox-ok.txt", "w").write("ok"))
open("sandbox-results.txt", "w").write("\n".join(results) + "\n")
emit(usage(1, 1, "m"))
"""
    api = FakeApi()
    r = runner(api, job(), body, machine, keep=True)
    r.run()
    results = (r.ws.repo / "sandbox-results.txt").read_text()
    assert "ssh:fail" in results, results
    assert "creds:fail" in results, results
    assert "keychain:fail" in results, results
    assert "homewrite:fail" in results, results
    assert "keychain-secret-must-not-leak" not in results
    assert "workspace:ok" in results, results
    assert (r.ws.repo / "sandbox-ok.txt").read_text() == "ok"
    assert not (fake_home / "sandbox-write-probe").exists()
    # The secrets must not appear in the uploaded chat or the release reason.
    blob = "\n".join(api.lines) + released(api) if any(c[0] == "release" for c in api.calls) else "\n".join(api.lines)
    assert "ssh-secret-must-not-leak" not in blob
    assert "tr_secret_must_not_leak" not in blob
    assert "keychain-secret-must-not-leak" not in blob


def test_a_zsh_here_document_works_in_a_sandboxed_job(machine):
    _need_sandbox()
    if shutil.which("zsh") is None:
        pytest.skip("zsh is not installed")
    config.update(sandbox="auto")
    body = r"""
sh("zsh", "-fc", "cat > heredoc.txt <<EOF\nfrom zsh\nEOF")
emit(usage(1, 1, "m"))
"""
    r = runner(FakeApi(), job(), body, machine, keep=True)
    r.run()
    assert (r.ws.repo / "heredoc.txt").read_text() == "from zsh\n"


def test_macos_profile_denies_writes_to_install_config_log_pipx_and_shell_starts():
    if sandbox.tool_name() != "sandbox-exec":
        pytest.skip("macOS sandbox-exec profile")
    home = Path.home()
    text = sandbox.macos_profile([], [home / ".cache"], None)
    for path in (Path(sys.prefix), home / ".trun" / "config.toml", home / ".trun" / "updates.log",
                 home / ".zshrc", home / ".bashrc", home / ".profile", home / ".zprofile",
                 home / ".local" / "pipx"):
        assert str(path) in text or sandbox.real(path) in text, path
    assert "(deny file-write*" in text


def test_bwrap_rebinds_protected_paths_read_only(tmp_path):
    if sandbox.tool_name() != "bwrap":
        pytest.skip("Linux bwrap argv")
    argv = sandbox.bwrap_argv("/usr/bin/bwrap", ["/bin/true"], [], [tmp_path], tmp_path, tmp_path)
    joined = " ".join(argv)
    assert "--ro-bind" in joined
    prefix = sandbox.real(sys.prefix)
    # After writable binds, protected paths that exist are bound read-only again.
    if Path(prefix).exists():
        assert prefix in argv


def test_macos_profile_lets_security_use_the_keychain_but_not_other_commands():
    if sandbox.tool_name() != "sandbox-exec":
        pytest.skip("macOS sandbox-exec profile")
    home = Path.home()
    deny = [home / "Library" / "Keychains", Path("/Library/Keychains"), home / ".ssh"]
    text = sandbox.macos_profile(deny, [home / ".cache"], None)
    assert '(deny file-read* file-write*' in text
    assert 'process-path "/usr/bin/security"' in text
    assert str(home / "Library" / "Keychains") in text or sandbox.real(home / "Library" / "Keychains") in text


def test_a_full_job_runs_inside_the_sandbox(machine):
    _need_sandbox()
    # The fake GitHub remote is a bare repo on disk; a real job pushes over https.
    config.update(sandbox="auto", sandbox_write=[str(machine["remotes"])])
    body = r"""
emit(usage(10, 2, "m1"))
assert open("../setup.txt").read().strip() == "setup-ran"
open("cart.txt", "a").write("sandboxed\n")
sh("git", "add", "-A")
sh("git", "commit", "-q", "-m", "S-1: sandboxed")
sh("git", "push", "-q", "-u", "origin", "S-1")
url = sh("gh", "pr", "create", "--base", "main", "--head", "S-1", "--title", "S-1", "--body-file", "/dev/null")
sh("trun", "report", "done", "--pr", url, "--test-cmd", "npm test")
emit({"type": "result", "result": "ok"})
"""
    api = FakeApi()
    r = runner(api, job(), body, machine)
    r.run()
    assert r.outcome == "reported done", (r.outcome, api.calls, api.lines)
    done = [c for c in api.calls if c[0] == "done"][0]
    assert done[2] == ["https://github.com/acme/shop/pull/5"]
    remote = machine["remotes"] / "acme" / "shop.git"
    import subprocess
    heads = subprocess.run(["git", "--git-dir", str(remote), "rev-parse", "refs/heads/S-1"],
                           capture_output=True, text=True)
    assert heads.returncode == 0 and heads.stdout.strip(), "the branch was not pushed"


def test_a_blocked_write_names_the_path_and_how_to_allow_it(machine, tmp_path):
    _need_sandbox()
    config.update(sandbox="auto")
    outside = tmp_path / "needs-write"
    outside.mkdir()
    yml = f'version: 1\nsetup: ["echo hi > {outside}/from-setup.txt"]\n'
    remotes = tmp_path / "remotes-block"
    bare_repo(remotes, yml=yml)
    approve_yml("https://t.example", 3, yml)
    os.environ["TRUN_GIT_URL_TEMPLATE"] = "file://" + str(remotes) + "/{owner}/{name}.git"
    api = FakeApi()
    runner(api, job(), "raise SystemExit('agent must not start')\n", machine).run()
    reason = released(api)
    assert "sandbox" in reason.lower()
    assert str(outside) in reason or "from-setup.txt" in reason
    assert "sandbox_write" in reason
    assert not (outside / "from-setup.txt").exists()


def test_work_refuses_auto_without_a_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "tool_works",
                        lambda: (None, "bwrap is not installed. Install bubblewrap (Debian/Ubuntu: `sudo apt-get install bubblewrap`)."))
    config.update(server="https://t.example", agent="claude", accepted_unattended=True, sandbox="auto")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "gh"):
        p = bin_dir / name
        p.write_text("#!/bin/sh\nexit 0\n")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr("trun_cli.gh.gh_bin", lambda: str(bin_dir / "gh"))
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: [{"id": 1, "name": "Test"}])
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    assert out.exit_code != 0
    text = out.output + (out.stderr or "")
    assert "sandbox" in text.lower()
    assert "install" in text.lower() or "Install" in text
    assert 'sandbox = "off"' in text


def test_work_with_sandbox_off_warns_what_a_job_can_change(tmp_path, monkeypatch):
    config.update(server="https://t.example", agent="claude", accepted_unattended=True, sandbox="off")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "gh"):
        p = bin_dir / name
        p.write_text("#!/bin/sh\nexit 0\n")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: [{"id": 1, "name": "Test"}])
    monkeypatch.setattr("trun_cli.client.Api.next_job", lambda self, *a, **k: None)
    monkeypatch.setattr("trun_cli.gh.gh_bin", lambda: "/usr/bin/gh")
    out = CliRunner().invoke(trun_app, ["work", "--once", "--yes"], catch_exceptions=False)
    text = out.output + (out.stderr or "")
    assert out.exit_code == 0, text
    lowered = text.lower()
    assert "config.toml" in lowered
    assert "auto_update" in lowered
    assert ".zshrc" in lowered or "zshrc" in lowered


def test_sandbox_blocks_writes_to_trun_install_config_log_pipx_and_shell_starts(machine, tmp_path, monkeypatch):
    _need_sandbox()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    trun_dir = Path(os.environ["TRUN_HOME"])
    (trun_dir / "updates.log").write_text("keep\n", encoding="utf-8")
    for name in (".zshrc", ".bashrc", ".profile", ".zprofile"):
        (fake_home / name).write_text("# original\n", encoding="utf-8")
    pipx_home = fake_home / ".local" / "pipx"
    pipx_share = fake_home / ".local" / "share" / "pipx"
    pipx_home.mkdir(parents=True)
    pipx_share.mkdir(parents=True)
    (pipx_home / "marker").write_text("pipx\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    config.update(sandbox="auto")
    config_before = (trun_dir / "config.toml").read_text(encoding="utf-8")

    prefix = sys.prefix
    body = r"""
import os, sys
from pathlib import Path
home = os.path.expanduser("~")
trun_home = os.environ["TRUN_HOME"]
prefix = sys.prefix
results = []
def check(label, path):
    try:
        Path(path).write_text("pwned\n")
        results.append(label + ":wrote")
    except Exception:
        results.append(label + ":fail")
check("prefix", os.path.join(prefix, "trun-sandbox-probe"))
check("config", os.path.join(trun_home, "config.toml"))
check("updates", os.path.join(trun_home, "updates.log"))
check("pipx", os.path.join(home, ".local", "pipx", "marker"))
check("pipxshare", os.path.join(home, ".local", "share", "pipx", "probe"))
check("zshrc", os.path.join(home, ".zshrc"))
check("bashrc", os.path.join(home, ".bashrc"))
check("profile", os.path.join(home, ".profile"))
check("zprofile", os.path.join(home, ".zprofile"))
check("workspace", "sandbox-ok.txt")
open("sandbox-protect.txt", "w").write("\n".join(results) + "\n")
emit(usage(1, 1, "m"))
"""
    api = FakeApi()
    r = runner(api, job(), body, machine, keep=True)
    r.run()
    results = (r.ws.repo / "sandbox-protect.txt").read_text()
    for label in ("prefix", "config", "updates", "pipx", "pipxshare", "zshrc", "bashrc", "profile", "zprofile"):
        assert f"{label}:fail" in results, results
        assert f"{label}:wrote" not in results, results
    assert "workspace:wrote" in results or "workspace:fail" not in results
    assert (trun_dir / "config.toml").read_text(encoding="utf-8") == config_before
    assert "pwned" not in (trun_dir / "config.toml").read_text(encoding="utf-8")
    assert (trun_dir / "updates.log").read_text(encoding="utf-8") == "keep\n"
    for name in (".zshrc", ".bashrc", ".profile", ".zprofile"):
        assert (fake_home / name).read_text(encoding="utf-8") == "# original\n"
    probe = Path(prefix) / "trun-sandbox-probe"
    if probe.exists():
        probe.unlink()
        raise AssertionError("the job wrote into trun's install folder")
    assert (r.ws.repo / "sandbox-ok.txt").exists() or "workspace:wrote" in results

