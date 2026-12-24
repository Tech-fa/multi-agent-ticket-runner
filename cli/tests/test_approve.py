"""A project's ticket-runner.yml commands must be approved on this machine before trun runs them."""

from __future__ import annotations

import yaml
from typer.testing import CliRunner

from helpers import YML, bare_repo
from trun_cli import approve, config, jobrun, projconf
from trun_cli.client import Api
from trun_cli.main import app as trun_app

from test_jobrun import FakeApi, job, machine, released, runner  # noqa: F401 - pytest fixtures

SERVER = "https://t.example"
NO_COMMANDS = "version: 1\nrequires: [git]\ntest: npm test\n"
CHANGED = """version: 1
requires: [git]
setup: ["echo setup-changed > ../setup.txt"]
test: npm test
cleanup: ["echo cleanup-ran > ../cleanup.txt"]
review:
  merge_method: squash
"""
WHITESPACE = """
# same commands, different layout
cleanup:
  - echo cleanup-ran > ../cleanup.txt
setup:
  - echo setup-ran > ../setup.txt
requires:
  - git
review:
  merge_method: squash
test: npm test
version: 1
"""


def cfg_of(yml: str) -> dict:
    return projconf.normalise(yaml.safe_load(yml) or {})


def setup_ran() -> bool:
    work = config.work_dir()
    if not work.is_dir():
        return False
    return any((p / "setup.txt").is_file() for p in work.iterdir() if p.is_dir())


def test_hash_ignores_whitespace_and_key_order():
    assert approve.digest(cfg_of(YML)) == approve.digest(cfg_of(WHITESPACE))
    shuffled = """cleanup: ["echo cleanup-ran > ../cleanup.txt"]
setup: ["echo setup-ran > ../setup.txt"]
requires: [git]
"""
    assert approve.digest(cfg_of(YML)) == approve.digest(cfg_of(shuffled))


def test_hash_changes_when_a_command_changes():
    assert approve.digest(cfg_of(YML)) != approve.digest(cfg_of(CHANGED))


def forget() -> None:
    path = config.home() / "approved.json"
    if path.exists():
        path.unlink()


def test_no_approval_releases_the_job_and_runs_no_command(machine):
    forget()
    api = FakeApi()
    runner(api, job(), "raise SystemExit('the agent must not start')\n", machine).run()
    assert released(api) == approve.REASON
    assert not setup_ran()
    assert 3 in jobrun.skipped_projects()


def test_after_approve_the_commands_run(machine, monkeypatch):
    forget()
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server=SERVER, agent="claude", accepted_unattended=True)
    monkeypatch.setattr(Api, "projects", lambda self: [
        {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"}])
    out = CliRunner().invoke(trun_app, ["approve", "shop", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "echo setup-ran" in out.output
    api = FakeApi()
    body = """\
        assert open("../setup.txt").read().strip() == "setup-ran"
        sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
        """
    runner(api, job(), body, machine).run()
    assert "done" in api.kinds() and "release" not in api.kinds()


def test_a_changed_setup_is_not_run_until_approved_again(machine, tmp_path, monkeypatch):
    approve.record(SERVER, 3, cfg_of(YML), "Shop")
    remotes = tmp_path / "remotes-changed"
    bare_repo(remotes, yml=CHANGED)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    api = FakeApi()
    runner(api, job(), "raise SystemExit('the agent must not start')\n", machine).run()
    assert released(api) == approve.REASON
    assert not setup_ran()
    approve.record(SERVER, 3, cfg_of(CHANGED), "Shop")
    api = FakeApi()
    runner(api, job(key="S-2"),
           "assert open('../setup.txt').read().strip() == 'setup-changed'\n", machine).run()
    assert "ended without reporting" in released(api)


def test_an_unchanged_file_does_not_ask_again(machine, tmp_path, monkeypatch):
    approve.record(SERVER, 3, cfg_of(YML), "Shop")
    remotes = tmp_path / "remotes-same"
    bare_repo(remotes, yml=WHITESPACE)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    api = FakeApi()
    runner(api, job(), "assert open('../setup.txt').read().strip() == 'setup-ran'\n", machine).run()
    assert "ended without reporting" in released(api)


def test_a_project_without_commands_runs(machine, tmp_path, monkeypatch):
    remotes = tmp_path / "remotes-none"
    bare_repo(remotes, yml=NO_COMMANDS)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    api = FakeApi()
    runner(api, job(), "pass\n", machine).run()
    assert "ended without reporting" in released(api)
    assert 3 not in jobrun.skipped_projects()


def test_approve_prints_the_difference_and_asks(machine, monkeypatch):
    approve.record(SERVER, 3, cfg_of(YML), "Shop")
    remotes = machine["tmp"] / "remotes-changed"
    bare_repo(remotes, yml=CHANGED)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server=SERVER)
    monkeypatch.setattr(Api, "projects", lambda self: [
        {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"}])
    out = CliRunner().invoke(trun_app, ["approve", "3"], input="n\n", catch_exceptions=False)
    assert out.exit_code == 1, out.output
    assert "setup-changed" in out.output and "setup-ran" in out.output
    assert not approve.is_approved(SERVER, 3, cfg_of(CHANGED))
    out = CliRunner().invoke(trun_app, ["approve", "Shop"], input="y\n", catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert approve.is_approved(SERVER, 3, cfg_of(CHANGED))


def test_approve_reads_commands_from_the_projects_base_branch(machine, tmp_path, monkeypatch):
    from helpers import git

    remotes = tmp_path / "remotes-develop"
    yml_main = 'version: 1\nsetup: ["echo from-main"]\n'
    yml_develop = 'version: 1\nsetup: ["echo from-develop"]\n'
    bare = bare_repo(remotes, yml=yml_main)
    seed = tmp_path / "seed-develop"
    git("clone", "--quiet", str(bare), str(seed))
    git("checkout", "--quiet", "-b", "develop", cwd=seed)
    (seed / "ticket-runner.yml").write_text(yml_develop)
    git("add", "ticket-runner.yml", cwd=seed)
    git("commit", "--quiet", "-m", "develop config", cwd=seed)
    git("push", "--quiet", "origin", "develop", cwd=seed)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server=SERVER, agent="claude", accepted_unattended=True)
    monkeypatch.setattr(Api, "projects", lambda self: [
        {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "develop"}])
    out = CliRunner().invoke(trun_app, ["approve", "shop", "--yes"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "echo from-develop" in out.output
    assert "echo from-main" not in out.output


def test_approve_list_shows_what_is_approved(machine, monkeypatch):
    approve.record(SERVER, 3, cfg_of(YML), "Shop")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server=SERVER)
    out = CliRunner().invoke(trun_app, ["approve", "--list"], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert "Shop" in out.output or "3" in out.output
    assert SERVER in out.output


def test_first_work_with_a_terminal_asks_instead_of_releasing(machine, monkeypatch):
    forget()
    monkeypatch.setattr(approve, "can_ask", lambda: True)
    monkeypatch.setattr(approve, "confirm", lambda: True)
    api = FakeApi()
    runner(api, job(), "assert open('../setup.txt').read().strip() == 'setup-ran'\n", machine).run()
    assert "ended without reporting" in released(api)
    assert approve.is_approved(SERVER, 3, cfg_of(YML))


def test_changed_commands_do_not_ask_during_work_even_with_a_terminal(machine, tmp_path, monkeypatch):
    approve.record(SERVER, 3, cfg_of(YML), "Shop")
    remotes = tmp_path / "remotes-changed"
    bare_repo(remotes, yml=CHANGED)
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    asked = []
    monkeypatch.setattr(approve, "can_ask", lambda: True)
    monkeypatch.setattr(approve, "confirm", lambda: asked.append(True) or True)
    api = FakeApi()
    runner(api, job(), "raise SystemExit('the agent must not start')\n", machine).run()
    assert released(api) == approve.REASON and asked == []
    assert not setup_ran()
