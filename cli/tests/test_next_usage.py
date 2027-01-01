"""The tokens of `trun next` jobs, against the real backend: which Claude Code session is counted, and which part of it."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from test_e2e import app_env, client, env, trun_as, world  # noqa: F401 - skips without the backend
from _jobs_fixtures import ticket
from ticket_runner.db import open_database
from ticket_runner.services.jobs import expire_leases
from trun_cli import config
from trun_cli.main import app as trun_app
from trun_cli.transcript import project_dir_name

NOT_COUNTED = "The tokens of this job were not counted."
SECRET_TEXT = "words of the session"


class Claude:
    """Claude Code sessions on this machine: their transcripts, and which one runs the next trun command."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.root = root
        self.monkeypatch = monkeypatch
        self.messages = 0
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))

    def runs_trun(self, session: str) -> None:
        self.monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)

    def terminal_runs_trun(self) -> None:
        self.monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)

    def uses(self, session: str, tokens: int, folder: str = "/home/alice/elsewhere", subagent: str = "",
             at: float | None = None) -> None:
        """One message of the session, written as Claude Code does: a line per content block, each with the usage."""
        self.messages += 1
        path = self.root / "projects" / project_dir_name(folder) / (session + ".jsonl")
        if subagent:
            path = path.parent / session / "subagents" / (subagent + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(time.time() if at is None else at, timezone.utc).isoformat()
        line = json.dumps({
            "type": "assistant", "timestamp": stamp.replace("+00:00", "Z"), "requestId": f"req{self.messages}",
            "message": {"id": f"msg{self.messages}", "model": "claude-test", "content": [{"type": "text", "text": SECRET_TEXT}],
                        "usage": {"input_tokens": tokens, "output_tokens": 1, "cache_read_input_tokens": 2,
                                  "cache_creation_input_tokens": 3}},
        })
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n" + line + "\n")


@pytest.fixture
def claude(tmp_path, monkeypatch) -> Claude:
    return Claude(tmp_path / "claude", monkeypatch)


def add_ticket(world, key: str) -> None:
    db = open_database()
    try:
        ticket(db, world["pid"], key)
    finally:
        db.close()


def expire_on_the_server() -> None:
    db = open_database()
    try:
        expire_leases(db, now=datetime.now(timezone.utc) + timedelta(hours=1))
        # The sweep ran in the future; the job ended now.
        db.execute("UPDATE job_runs SET ended_at = :now WHERE outcome = 'expired'",
                   {"now": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    finally:
        db.close()


def inputs(world) -> list[tuple[int, str]]:
    return [(r["input_tokens"], r["usage_source"]) for r in world["runs"]()]


def test_a_session_in_another_folder_is_counted_from_the_start_of_the_job(world, claude):
    claude.runs_trun("driver")
    claude.uses("driver", 1000)
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    claude.uses("driver", 5, subagent="agent-1")
    claude.uses("bystander", 7000)
    out = trun_as(world, "alice", "report", "need-help", "--note", "Which cart?")
    assert NOT_COUNTED not in out
    row = world["runs"]()[0]
    assert (row["input_tokens"], row["output_tokens"], row["cache_read_tokens"], row["cache_write_tokens"]) == (15, 2, 4, 6)
    assert (row["usage_source"], row["model"]) == ("measured", "claude-test")
    assert not any(SECRET_TEXT in r["body"] for r in world["requests"])


def test_two_jobs_in_one_session_each_get_their_own_tokens(world, claude):
    claude.runs_trun("driver")
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    trun_as(world, "alice", "release", "--reason", "later")
    claude.uses("driver", 1000)
    trun_as(world, "alice", "next")
    claude.uses("driver", 20)
    trun_as(world, "alice", "release", "--reason", "later")
    assert inputs(world) == [(10, "measured"), (20, "measured")]


def test_a_released_job_takes_self_reported_tokens(world, claude):
    trun_as(world, "alice", "next")
    trun_as(world, "alice", "release", "--reason", "later", "--usage-input", "400", "--usage-output", "40")
    assert inputs(world) == [(400, "self_reported")]


def test_a_session_started_in_the_workspace_is_counted_when_a_terminal_runs_trun(world, claude):
    claude.terminal_runs_trun()
    trun_as(world, "alice", "next")
    (entry,) = config.runs().values()
    claude.uses("inside", 30, folder=entry["workspace"] + "/repo")
    trun_as(world, "alice", "release", "--reason", "later")
    assert inputs(world) == [(30, "measured")]


def test_a_command_run_inside_the_workspace_still_counts_only_this_job(world, claude, monkeypatch):
    claude.runs_trun("driver")
    claude.uses("driver", 1000)
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    (entry,) = config.runs().values()
    monkeypatch.chdir(Path(entry["workspace"]) / "repo")
    trun_as(world, "alice", "release", "--reason", "later")
    assert inputs(world) == [(10, "measured")]


def test_nothing_is_sent_when_one_session_has_two_open_jobs(world, claude):
    add_ticket(world, "S-2")
    claude.runs_trun("driver")
    trun_as(world, "alice", "next")
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    for key in ("S-1", "S-2"):
        out = trun_as(world, "alice", "release", key, "--reason", "later")
        assert NOT_COUNTED in out and "--usage-input" in out and "trun work" in out
    assert inputs(world) == [(0, "unavailable"), (0, "unavailable")]


def test_nothing_is_sent_when_another_session_ends_the_job(world, claude):
    claude.runs_trun("first")
    trun_as(world, "alice", "next")
    claude.uses("first", 10)
    claude.uses("second", 20)
    claude.runs_trun("second")
    assert NOT_COUNTED in trun_as(world, "alice", "release", "--reason", "later")
    assert inputs(world) == [(0, "unavailable")]


@pytest.mark.parametrize("command", [["heartbeat"], ["release", "--reason", "later"], ["report", "need-help", "--note", "x"]])
def test_the_usage_of_a_job_whose_lease_ended_is_sent_when_trun_finds_out(world, claude, command):
    claude.runs_trun("driver")
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    expire_on_the_server()
    result = CliRunner().invoke(trun_app, command)
    assert result.exit_code == 1 and "has ended" in result.output, result.output
    assert world["runs"]()[0]["outcome"] == "expired" and inputs(world) == [(10, "measured")]
    assert config.runs() == {}


@pytest.mark.parametrize("command", [["status"], ["work", "--once"]])
def test_an_ended_job_found_by_another_command_is_counted_to_the_end_of_its_lease(world, claude, command):
    claude.runs_trun("driver")
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    (run_id,) = config.runs()
    config.put_run(run_id, {"lease_expires_at": datetime.now(timezone.utc).isoformat()})
    claude.uses("driver", 1000)
    expire_on_the_server()
    trun_as(world, "alice", *command)
    assert inputs(world)[0] == (10, "measured")


def test_a_lapsed_job_stops_where_the_next_job_of_its_session_starts(world, claude):
    add_ticket(world, "S-2")
    claude.runs_trun("driver")
    trun_as(world, "alice", "next")
    claude.uses("driver", 10)
    (first,) = config.runs()
    config.put_run(first, {"lease_expires_at": datetime.now(timezone.utc).isoformat()})
    trun_as(world, "alice", "next")
    claude.uses("driver", 20)
    trun_as(world, "alice", "release", "S-1", "--reason", "later")
    trun_as(world, "alice", "release", "S-2", "--reason", "later")
    assert inputs(world) == [(10, "measured"), (20, "measured")]
