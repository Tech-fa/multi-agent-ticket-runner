import pytest

from _jobs_fixtures import at, member, project, user
from ticket_runner.services import jobs
from ticket_runner.services.jobs import append_log
from ticket_runner.services.log_scrub import board_help_note, scrub_host_paths, scrub_secrets
from ticket_runner.services.runner import ticket_agent_file, ticket_chat_entries

GITHUB = "ghp_TESTTOKENVALUE0123456789abcdef12"
GHO = "gho_TESTTOKENVALUE0123456789abcdef12"
GHU = "ghu_TESTTOKENVALUE0123456789abcdef12"
GHS = "ghs_TESTTOKENVALUE0123456789abcdef12"
GH_PAT = "github_pat_11AAAAAAA0TESTTOKENVALUE0123456789abcdef"
OPENAI = "sk-proj-TESTTOKENVALUE0123456789abcdef"
ANTHROPIC = "sk-ant-api03-TESTTOKENVALUE0123456789abcdef"
AWS = "AKIAIOSFODNN7EXAMPLE"
SLACK = "xoxb-TESTTOKENVALUE0123456789abcd"
COMMIT = "9f3c2a1b0e8d7c6b5a4938271605f4e3d2c1b0a9"
PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAtestkeymaterial0123456789abcdef\n"
    "-----END RSA PRIVATE KEY-----"
)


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
    assert "alice" not in scrub_host_paths("/Users/alice/.grok/sessions/x.json")
    assert scrub_host_paths("/Users/alice/.grok/sessions/x.json") == "[grok]"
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


def test_scrub_github_tokens_by_shape():
    for token in (GITHUB, GHO, GHU, GHS, GH_PAT):
        out = scrub_secrets("printed " + token + " here")
        assert token not in out
        assert "[redacted]" in out


def test_scrub_sk_and_sk_ant_keys():
    assert OPENAI not in scrub_secrets("key " + OPENAI)
    assert ANTHROPIC not in scrub_secrets("key " + ANTHROPIC)


def test_scrub_aws_key_id():
    assert AWS not in scrub_secrets("id " + AWS)


def test_scrub_slack_token():
    assert SLACK not in scrub_secrets("slack " + SLACK)


def test_scrub_private_key_block():
    out = scrub_secrets("before\n" + PEM + "\nafter")
    assert "BEGIN RSA PRIVATE KEY" not in out
    assert "MIIEowIBAAKCAQEAtestkeymaterial0123456789abcdef" not in out
    assert "before" in out and "after" in out


def test_scrub_authorization_headers():
    bearer = scrub_secrets("Authorization: Bearer super-secret-bearer-token")
    basic = scrub_secrets("Authorization: Basic dXNlcjpwYXNzd29yZA==")
    assert "super-secret-bearer-token" not in bearer
    assert "dXNlcjpwYXNzd29yZA==" not in basic


def test_scrub_authorization_headers_keeps_json_chat_lines():
    import json

    for text in (
        "Authorization: Bearer super-secret-bearer-token",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==",
    ):
        line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        out = scrub_secrets(line)
        parsed = json.loads(out)
        shown = parsed["message"]["content"][0]["text"]
        assert "super-secret-bearer-token" not in out
        assert "dXNlcjpwYXNzd29yZA==" not in out
        assert "[redacted]" in shown
        entries = ticket_chat_entries(out + "\n")
        assert entries and entries[0]["role"] == "agent"
        assert "[redacted]" in entries[0]["text"]


def test_scrub_password_in_url():
    out = scrub_secrets("connect postgres://alice:s3cret-password@db.internal:5432/app")
    assert "s3cret-password" not in out
    assert "postgres://alice:[redacted]@db.internal:5432/app" in out


def test_ordinary_words_and_commit_ids_are_untouched():
    text = "the token expired; use the deploy key; commit " + COMMIT
    assert scrub_secrets(text) == text


def test_shared_log_scrubs_shaped_secrets(team):
    db = team["db"]
    job = nxt(db, team["alice"])
    key = job["ticket"]["key"]
    append_log(db, team["alice"], job["run_id"], ["printed " + GITHUB], now=at(1))
    raw = open(ticket_agent_file(key, "log")).read()
    assert GITHUB not in raw
    assert "[redacted]" in raw


def test_secret_split_across_two_uploaded_batches_of_one_line(team):
    db = team["db"]
    job = nxt(db, team["alice"])
    key = job["ticket"]["key"]
    append_log(db, team["alice"], job["run_id"], ["the key is " + GITHUB[:18]], now=at(1))
    append_log(db, team["alice"], job["run_id"], [GITHUB[18:] + " done"], now=at(2))
    raw = open(ticket_agent_file(key, "log")).read()
    assert GITHUB not in raw
    assert GITHUB[:18] not in raw
    assert "[redacted]" in raw


def test_need_help_note_and_test_output_are_scrubbed(team):
    from _jobs_fixtures import app, check, pr_obj, pr_routes, ticket
    from ticket_runner.db import fetch_one

    db = team["db"]
    job = nxt(db, team["alice"])
    jobs.report_need_help(db, team["alice"], job["run_id"], "failed with " + GITHUB, now=at(2))
    note = fetch_one(db, "SELECT help_note FROM tickets WHERE ticket_key = 'S-1'")["help_note"]
    assert GITHUB not in note
    assert "[redacted]" in note

    job2 = nxt(db, team["alice"], now=at(3))
    assert job2["ticket"]["key"] == "S-1"
    client, _ = app(pr_routes(pr_obj(ref="S-1"), checks=[check("ci/test", "success")]))
    jobs.report_done(db, team["alice"], job2["run_id"], ["https://github.com/acme/shop/pull/5"],
                     "npm test", "leaked " + OPENAI, lookup=client, now=at(4))
    evidence = fetch_one(db, "SELECT evidence FROM tickets WHERE ticket_key = 'S-1'")["evidence"]
    assert OPENAI not in evidence
    assert "[redacted]" in evidence