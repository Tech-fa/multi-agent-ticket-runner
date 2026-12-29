"""Who the commits of a job are by: the saved identity, git's own settings, and neither. Git is real."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from helpers import approve_yml, bare_repo, fake_agent, fake_gh, git, trun_shim
from test_jobrun import FakeApi, job
from trun_cli import client, config, identity, jobrun, limits
from trun_cli.client import Api
from trun_cli.main import app as trun_app

SERVER = "https://t.example"
COMMAND = "trun git-identity --name"
REPORT = 'sh("trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")\n'
COMMIT = 'open("a.txt", "w").write("a")\nsh("git", "add", "-A")\nsh("git", "commit", "-qm", "work")\n'


def run(*args):
    return CliRunner().invoke(trun_app, list(args), catch_exceptions=False)


def save(name="Ada Saved", email="ada@saved.example"):
    config.update(git_identity={"name": name, "email": email})


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A HOME of its own with no git identity, and none saved in config.toml."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("XDG_CONFIG_HOME", "EMAIL", "GIT_CONFIG_GLOBAL"):
        monkeypatch.delenv(name, raising=False)
    config.update(git_identity=None, env_keep=["GIT_CONFIG_NOSYSTEM"])
    return folder


@pytest.fixture
def machine(home, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remotes = tmp_path / "remotes"
    remote = bare_repo(remotes)
    fake_gh(bin_dir, tmp_path / "gh.log")
    trun_shim(bin_dir)
    fake_agent(bin_dir, "claude", "")
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TRUN_GIT_URL_TEMPLATE", "file://" + str(remotes) + "/{owner}/{name}.git")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server=SERVER, agent="claude", accepted_unattended=True, can=[])
    approve_yml(SERVER, 3)
    monkeypatch.setattr(Api, "projects", lambda self: [{"id": 3, "name": "Shop", "github_repo": "acme/shop"}])
    monkeypatch.setattr(Api, "budget", lambda self, project_id: None)
    return {"bin": bin_dir, "remote": remote, "home": home, "remotes": remotes}


def gitconfig(home: Path, text: str) -> None:
    (home / ".gitconfig").write_text(text)


def run_job(machine, body: str, who, said=None, **settings):
    fake_agent(machine["bin"], "claude", body)
    api = FakeApi()
    s = jobrun.Settings(machine="box", agent="claude", log_seconds=0.2, identity=who, **settings)
    r = jobrun.JobRunner(api, job(), s, threading.Event(), say=(said.append if said is not None else lambda _t: None))
    r.run()
    return api, r


def authors(remote: Path, ref: str = "S-1") -> str:
    return git("log", "-1", "--format=%an <%ae> / %cn <%ce>", ref, cwd=remote)


# --- finding it ---------------------------------------------------------------------------------------------

def test_the_saved_identity_wins_over_git_settings(home):
    gitconfig(home, "[user]\n\tname = Global\n\temail = global@example.com\n")
    save()
    who = identity.find()
    assert (who.name, who.email, who.source) == ("Ada Saved", "ada@saved.example", str(config.config_path()))


def test_git_settings_with_include_if_for_the_work_folder(home):
    (home / "work.inc").write_text("[user]\n\tname = By Folder\n\temail = folder@example.com\n")
    gitconfig(home, f'[user]\n\tuseConfigOnly = true\n[includeIf "gitdir:{config.work_dir()}/"]\n\tpath = work.inc\n')
    who = identity.find()
    assert (who.name, who.email) == ("By Folder", "folder@example.com")
    assert "work.inc" in who.source
    assert not list(config.work_dir().iterdir())  # the throwaway repository is gone


def test_git_settings_with_include_if_for_the_projects_remote(home):
    (home / "acme.inc").write_text("[user]\n\tname = By Remote\n\temail = remote@example.com\n")
    gitconfig(home, '[includeIf "hasconfig:remote.*.url:https://github.com/acme/**"]\n\tpath = acme.inc\n')
    assert identity.find(repo="acme/shop").name == "By Remote"
    with pytest.raises(identity.IdentityError):
        identity.find(repo="other/shop")


def test_a_guess_is_not_an_identity(home):
    gitconfig(home, "[user]\n\tname = Only A Name\n")  # git would guess user@host
    with pytest.raises(identity.IdentityError, match=COMMAND):
        identity.find()


def test_half_a_saved_identity_is_an_error(home):
    gitconfig(home, "[user]\n\tname = Global\n\temail = global@example.com\n")
    config.update(git_identity={"name": "Ada"})
    with pytest.raises(identity.IdentityError, match="needs a name and an email"):
        identity.find()


# --- the job ------------------------------------------------------------------------------------------------

def test_commits_of_a_job_have_the_saved_author_and_committer(machine):
    gitconfig(machine["home"], "[user]\n\tname = Global\n\temail = global@example.com\n"
                               "[author]\n\tname = Other\n[committer]\n\temail = other@example.com\n")
    before = (machine["home"] / ".gitconfig").read_text()
    save()
    api, _ = run_job(machine, COMMIT + 'sh("git", "push", "-q", "origin", "HEAD:S-1")\n' + REPORT, identity.find())
    assert "done" in api.kinds()
    assert authors(machine["remote"]) == "Ada Saved <ada@saved.example> / Ada Saved <ada@saved.example>"
    assert (machine["home"] / ".gitconfig").read_text() == before


def test_an_agents_own_variables_cannot_replace_the_identity(machine, monkeypatch):
    save()
    monkeypatch.setattr("trun_cli.adapters.ClaudeAdapter.env", lambda self, base=None: {"GIT_AUTHOR_NAME": "Claude"})
    run_job(machine, COMMIT + 'sh("git", "push", "-q", "origin", "HEAD:S-1")\n' + REPORT, identity.find())
    assert authors(machine["remote"]).startswith("Ada Saved <ada@saved.example> /")


def test_trun_commits_unfinished_work_with_the_identity(machine, monkeypatch):
    save()
    monkeypatch.setattr(jobrun.JobRunner, "_decide", lambda self, why, code: self._give_back_for_limit())
    monkeypatch.setattr(jobrun.JobRunner, "_give_back_for_limit", lambda self: self._save_work_for_limit())
    run_job(machine, 'open("half.txt", "w").write("half")\n', identity.find())
    assert authors(machine["remote"]) == "Ada Saved <ada@saved.example> / Ada Saved <ada@saved.example>"
    assert limits.kept_workspace("S-1") is None


def test_other_authors_are_named_and_the_report_is_still_sent(machine):
    save()
    said: list[str] = []
    body = COMMIT + """\
sh("git", "commit", "-q", "--allow-empty", "-m", "mine too")
sh("git", "commit", "-q", "--allow-empty", "--author", "Grok Build <grok@x.ai>", "-m", "not mine")
sh("git", "push", "-q", "origin", "HEAD:S-1")
""" + REPORT
    api, r = run_job(machine, body, identity.find(), said)
    assert "done" in api.kinds() and r.outcome == "reported done"
    warning = "\n".join(line for line in said if "Warning" in line)
    sha = git("rev-parse", "--short", "S-1", cwd=machine["remote"])
    assert f"{sha} by Grok Build <grok@x.ai>" in warning and warning.count(" by Grok") == 1
    assert warning.count("\n") == 1  # only that commit is named
    assert authors(machine["remote"]).startswith("Grok Build")  # not rewritten


def test_merging_the_base_branch_or_an_older_commit_is_no_warning(machine, tmp_path):
    save()
    work = tmp_path / "someone"
    git("clone", "-q", str(machine["remote"]), str(work))
    git("commit", "-q", "--allow-empty", "-m", "earlier run", cwd=work)  # by "t"
    git("push", "-q", "origin", "HEAD:S-1", cwd=work)
    git("reset", "-q", "--hard", "HEAD~1", cwd=work)
    git("commit", "-q", "--allow-empty", "-m", "on main", cwd=work)
    said: list[str] = []
    hook = f'sh("git", "-C", {str(work)!r}, "push", "-q", "origin", "HEAD:main")\n'
    body = hook + 'sh("git", "fetch", "-q", "origin")\nsh("git", "merge", "-q", "--no-edit", "origin/main")\n' + COMMIT + REPORT
    api, _ = run_job(machine, body, identity.find(), said)
    assert "done" in api.kinds() and not [line for line in said if "Warning" in line]


def test_the_email_never_reaches_the_server(machine, monkeypatch):
    save(email="a@b.co")  # shorter than the usual 8 characters of a secret
    sent: list[str] = []

    class Http:
        def request(self, method, url, content=None, params=None, headers=None, files=None, data=None):
            import httpx

            sent.append(url + (content or b"").decode() + str(params))
            body = {"token": "ghs_x" * 8, "expires_at": ""} if url.endswith("github-token") else {}
            return httpx.Response(200, json=body)

        def close(self):
            pass

    monkeypatch.setattr(client, "HTTP_FACTORY", lambda server: Http())
    fake_agent(machine["bin"], "claude", COMMIT + """\
shown = sh("git", "log", "-1", "--format=by %an at %ae")
emit(usage(1, 1, "m1"))
emit({"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": shown}]}})
print(shown, file=sys.stderr, flush=True)
sh("trun", "report", "need-help", "--note", shown)
""")
    s = jobrun.Settings(machine="box", agent="claude", log_seconds=0.2, identity=identity.find())
    j = job()
    j["ticket"]["files"] = []
    jobrun.JobRunner(Api(SERVER, "tr_x"), j, s, threading.Event(), say=lambda _t: None).run()
    everything = "\n".join(sent)
    assert "by Ada Saved at [redacted]" in everything and '"need_help"' in everything
    assert "a@b.co" not in everything


# --- trun work and trun next --------------------------------------------------------------------------------

def merge_job(key):
    return {"run_id": "run_" + key, "kind": "merge", "ticket": {"key": key}}


def offer(monkeypatch, jobs):
    """Api.next_job hands out these jobs, and refuses to be asked for anything but merges."""
    asked, ran = [], []

    def next_job(self, machine, agent, kinds=None, project_id=None, **kw):
        asked.append(kinds)
        return jobs.pop(0) if jobs else None

    def run_it(self):
        ran.append(self.key)
        self.outcome = "merged"

    monkeypatch.setattr(Api, "next_job", next_job)
    monkeypatch.setattr(jobrun.JobRunner, "run", run_it)
    return asked, ran


@pytest.mark.parametrize("command", [("work",), ("work", "--once"), ("next",)])
def test_without_an_identity_no_job_is_taken(machine, monkeypatch, command):
    asked, ran = offer(monkeypatch, [])
    out = run(*command)
    assert out.exit_code == 1 and COMMAND in out.output
    assert asked == [["merge"]] and ran == []


def test_without_an_identity_waiting_merges_still_run(machine, monkeypatch):
    asked, ran = offer(monkeypatch, [merge_job("S-1"), merge_job("S-2")])
    out = run("work")
    assert out.exit_code == 1 and COMMAND in out.output
    assert ran == ["S-1", "S-2"] and asked == [["merge"]] * 3
    asked, ran = offer(monkeypatch, [merge_job("S-3")])
    out = run("next")
    assert out.exit_code == 0, out.output
    assert ran == ["S-3"] and asked == [["merge"]]


def test_a_merge_given_back_does_not_loop(machine, monkeypatch):
    asked, _ = offer(monkeypatch, [merge_job("S-1"), merge_job("S-1")])
    monkeypatch.setattr(jobrun.JobRunner, "run", lambda self: setattr(self, "outcome", "released: no token"))
    assert run("work").exit_code == 1
    assert len(asked) == 1


def test_work_gives_the_identity_to_its_jobs(machine, monkeypatch):
    gitconfig(machine["home"], "[user]\n\tname = Global\n\temail = global@example.com\n")
    given = []
    asked, _ = offer(monkeypatch, [job()])
    monkeypatch.setattr(jobrun.JobRunner, "run", lambda self: given.append(self.settings.identity))
    out = run("work", "--once")
    assert out.exit_code == 0, out.output
    assert asked == [None] and [(w.name, w.email) for w in given] == [("Global", "global@example.com")]
    assert "Commits by: Global" in out.output and "global@example.com" not in out.output


def test_next_prints_the_variables_and_report_done_warns(machine, monkeypatch):
    save(name="Ada O'Saved")
    api = FakeApi()
    monkeypatch.setattr(Api, "next_job", lambda self, *a, **kw: job())
    for name in ("github_token", "file_bytes", "heartbeat"):
        monkeypatch.setattr(Api, name, lambda self, *a, _name=name, **kw: getattr(api, _name)(*a, **kw))
    monkeypatch.setattr(Api, "report_done", lambda self, *a, **kw: api.report_done(*a, **kw))
    out = run("next")
    assert out.exit_code == 0, out.output
    lines = [line.strip() for line in out.output.splitlines() if line.strip().startswith("export GIT_")]
    assert len(lines) == 8  # in the brief and at the end
    (_, entry), = config.runs().items()
    repo = Path(entry["workspace"]) / "repo"
    script = "\n".join(lines[:4]) + "\ngit commit -q --allow-empty -m mine\n" \
        "git commit -q --allow-empty --author 'Claude <claude@x.ai>' -m other\n"
    subprocess.run(["/bin/sh", "-ec", script], cwd=repo, check=True)
    assert git("log", "-1", "--skip=1", "--format=%an/%ce", cwd=repo) == "Ada O'Saved/ada@saved.example"
    out = run("report", "done", "--pr", "https://github.com/acme/shop/pull/5", "--test-cmd", "npm test")
    assert out.exit_code == 0, out.output
    assert "done" in api.kinds() and out.output.count(" by Claude <claude@x.ai>") == 1
    assert "Reported." in out.output or "In review." in out.output


# --- the command and status ----------------------------------------------------------------------------------

def test_git_identity_saves_and_shows(home):
    out = run("git-identity")
    assert out.exit_code == 1 and COMMAND in out.output
    out = run("git-identity", "--name", "Ada")
    assert out.exit_code == 1 and "Pass both" in out.output
    out = run("git-identity", "--name", "Ada", "--email", "ada@example.com")
    assert out.exit_code == 0 and "becomes public in the commits of a public repository" in out.output
    assert config.load()["git_identity"] == {"name": "Ada", "email": "ada@example.com"}
    assert not (home / ".gitconfig").exists()
    out = run("git-identity")
    assert "Ada <ada@example.com>" in out.output and str(config.config_path()) in out.output
    assert run("git-identity", "--email", "new@example.com").exit_code == 0  # the saved name stays
    assert config.load()["git_identity"] == {"name": "Ada", "email": "new@example.com"}


@pytest.mark.parametrize("name,email", [("Ada", "not-an-email"), ("Ada <x>", "a@example.com"), ("A\nB", "a@example.com")])
def test_git_identity_refuses_what_git_cannot_write(home, name, email):
    assert run("git-identity", "--name", name, "--email", email).exit_code == 1
    assert "git_identity" not in config.load()


def test_git_identity_shows_the_git_settings_file(home):
    gitconfig(home, "[user]\n\tname = Global\n\temail = global@example.com\n")
    out = run("git-identity")
    assert out.exit_code == 0 and "Global <global@example.com>" in out.output and ".gitconfig" in out.output


def test_status_shows_the_name(home, monkeypatch):
    save()
    out = run("status")
    assert "Commits by: Ada Saved." in out.output and "ada@saved.example" not in out.output
    config.update(git_identity=None)
    assert COMMAND in run("status").output
    monkeypatch.setenv("TRUN_RUN_ID", "run_1")  # inside a job config.toml is closed
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Of The Job")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "job@example.com")
    assert "Commits by: Of The Job." in run("status").output


def test_the_brief_says_the_author_is_set():
    rules = Path(__file__).resolve().parents[2] / "backend" / "ticket_runner" / "briefs" / "rules.md"
    text = rules.read_text(encoding="utf-8")
    assert "The commit author is already set" in text and "Do not choose or change it" in text
    assert json.dumps(text).count("git settings (`user.name`") == 0
