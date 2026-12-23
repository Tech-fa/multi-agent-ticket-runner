import pytest

from _jobs_fixtures import at, member, project, user
from ticket_runner.services import jobs
from ticket_runner.services.jobs import append_log
from ticket_runner.services.log_scrub import board_help_note, scrub_host_paths
from ticket_runner.services.runner import ticket_agent_file, ticket_chat_entries


@pytest.fixture
def team(db):
    from _jobs_fixtures import ticket

    pid = project(db)
    alice = user(db, "alice", 1)
    member(db, pid, alice)
    ticket(db, pid, "S-1")
    return {"db": db, "pid": pid, "alice": alice}


@pytest.fixture
def db(dbpath):
    from ticket_runner.db import open_database

    conn = open_database(dbpath)
    yield conn
    conn.close()


@pytest.fixture
def dbpath(pg_database, monkeypatch):
    monkeypatch.delenv("AGENT_QUIET_RETRIES", raising=False)
    return pg_database


def nxt(db, u, now=None, **kw):
    return jobs.next_job(db, u, "laptop", "claude", now=now or at(0), **kw)


def test_scrub_host_paths_strips_trun_workspaces():
    host = "/home/dev/.trun/work/S-1-a1b2c3/repo/src/cart.ts"
    assert scrub_host_paths(host) == "src/cart.ts"
    assert ".trun/work" not in scrub_host_paths("/Users/alice/.trun/work/RUN-4-x/repo/pkg/mod.ts")
    assert scrub_host_paths(r"C:\Users\bob\.trun\work\RUN-1-abc\repo\src\a.ts") == r"src\a.ts"


def test_scrub_host_paths_masks_other_home_and_tooling_paths():
    assert "alice" not in scrub_host_paths("/Users/alice/projects/myapp/src/main.py")
    assert scrub_host_paths("/Users/alice/projects/myapp/src/main.py") == "[home]/projects/myapp/src/main.py"
    assert scrub_host_paths("~/.trun/mirrors/Tech-fa__repo.git") == "[trun]"
    assert "alice" not in scrub_host_paths("/Users/alice/.cursor/projects/Users-alice-code/agent-transcripts/x.jsonl")
    assert scrub_host_paths("listed /home/dev/Downloads/pkg.tar and ~/secrets/key.pem") == (
        "listed [home]/Downloads/pkg.tar and [home]"
    )


def test_board_help_note_drops_appended_agent_output():
    long_note = (
        "The job lease expired 2 times: no heartbeat from the agent for 5 minutes. "
        "It needs a person to look: open the ticket's Log.\n\n"
        "The agent's last output:\n" + ("line\n" * 80)
    )
    short = board_help_note(long_note, "need_help")
    assert "The agent's last output" not in short
    assert "no heartbeat" in short
    assert len(short) < 250


def test_board_help_note_keeps_blocked_on_for_agents():
    note = (
        "Implementation stuck, attempt 3 of 3 (alice): **Blocked on**: choosing the cache backend.\n\n"
        "3 agents in a row could not get past this. It needs a person."
    )
    assert board_help_note(note, "need_help") == "choosing the cache backend."


def test_board_help_note_passes_through_todo_notes():
    assert board_help_note("Continue the existing branch.", "todo") == "Continue the existing branch."


def test_shared_log_scrubs_workspace_paths(team):
    db = team["db"]
    job = nxt(db, team["alice"])
    key = job["ticket"]["key"]
    host_path = "/home/dev/.trun/work/S-1-a1b2c3/repo/a.txt"
    append_log(
        db,
        team["alice"],
        job["run_id"],
        [f'{{"type":"tool_call","tool_call":{{"readToolCall":{{"args":{{"path":"{host_path}"}}}}}}}}'],
        now=at(1),
    )
    raw = open(ticket_agent_file(key, "log")).read()
    assert ".trun/work" not in raw
    tool_lines = [e for e in ticket_chat_entries(raw) if e["role"] == "tool"]
    assert tool_lines and host_path not in tool_lines[-1]["text"]