"""tests/run.php tests whose subject is src/drafts.php.

The PHP run test starts a fake agent shell script. Here nothing is started: the shell line that
start_draft_agent builds is captured instead of run, the test writes the answer where the agent's
stdout would go, and pid_matches reports the agent as gone.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import types

import pytest
from _core_fixtures import raises_value_error, sample_with_requirements  # noqa: F401

from ticket_runner.db import fetch_all, fetch_value, memory_db
from ticket_runner.services import drafts
from ticket_runner.services.drafts import (accept_draft, discard_draft, draft_command, draft_once, draft_ticket_input,
                                           extract_draft_json, load_draft, open_draft_requirement_ids, plan_draft,
                                           queue_draft, retry_draft, set_draft_status)
from ticket_runner.services.projects import create_project
from ticket_runner.services.reqcatalog import add_requirement, delete_requirement, requirement_catalogue, update_requirement
from ticket_runner.services.tickets import list_tickets, load_ticket
from ticket_runner.services.workitems import (criterion_covers, import_work_items, item_requirement_ids, requirement_coverage,
                                              ticket_dependencies, ticket_spec)


@pytest.fixture
def draft_fixture(tmp_path, monkeypatch):
    """A project with the sample backlog and requirements, its storage and drafts in a temp folder."""
    (tmp_path / "repo").mkdir()
    monkeypatch.setenv("PROJECT_STORAGE", str(tmp_path / "storage"))
    monkeypatch.setenv("DRAFTS_DIR", str(tmp_path / "drafts"))
    monkeypatch.delenv("AGENT_BIN", raising=False)
    db = memory_db()
    id = int(create_project(db, "Shop", os.path.realpath(tmp_path / "repo"), "main", "", "S")["id"])
    import_work_items(db, sample_with_requirements(), id)
    return db, id, tmp_path


def sample_draft_answer() -> dict:
    return {
        "summary": "TR-01 fits Scaffold; NFR-OPS-01 needs its own ticket.",
        "links": [{
            "ticket": "WI-001",
            "requirements": ["TR-01"],
            "criteria": [{"id": "AC-2", "covers": ["TR-01"]}],
            "reason": "The scaffold already lists every legacy action.",
        }],
        "tickets": [{
            "title": "Uptime alerting",
            "description": "Alert when the service is down.",
            "epic": "E01", "phase": 1, "priority": "should", "estimate_days": 2,
            "depends_on": ["WI-001"],
            "goal": "Someone hears within a minute.",
            "context": {"short_name": "Alerts", "why": "Outages go unseen.", "provides": "A pager hook.", "terms": []},
            "scope": {"in": ["Health check", "Pager"], "out": ["Dashboards"]},
            "deliverables": ["alerting.yml"],
            "decisions": ["Use the existing health route."],
            "done_looks_like": ["A stopped service pages."],
            "human_checks": [],
            "requirements": ["NFR-OPS-01"],
            "acceptance_criteria": [{"id": "AC-1", "criterion": "Given the service stops, a page is sent.", "verification": "integration",
                                     "threshold": "within 60 s", "covers": ["NFR-OPS-01"]}],
        }],
    }


def test_drafts_the_answer_is_read_from_the_cli_envelope_and_checked_against_the_project(draft_fixture):
    db, id, _ = draft_fixture
    add_requirement(db, id, {"id": "NFR-OPS-01", "kind": "non-functional", "text": "Alert on outage."})
    answer = sample_draft_answer()
    fenced = "Plan below.\n\n```json\n" + json.dumps(answer) + "\n```\n"
    assert extract_draft_json(json.dumps({"type": "result", "is_error": False, "result": fenced})) == answer, "envelope with a fenced block not read"
    assert extract_draft_json("Sure. " + json.dumps(answer) + " Done.") == answer, "bare object not read"
    assert extract_draft_json(json.dumps(answer)) == answer, "plain object not read"
    with pytest.raises(RuntimeError):
        extract_draft_json(json.dumps({"result": "I could not do it."}))
    plan = plan_draft(db, id, answer, ["TR-01", "NFR-OPS-01"])
    assert len(plan["links"]) == 1 and len(plan["tickets"]) == 1, "plan shape"

    def problems(a: dict, asked: list[str]) -> str:
        return raises_value_error(plan_draft, db, id, a, asked) or ""

    assert "FR-REG-04 is in no link" in problems(answer, ["TR-01", "NFR-OPS-01", "FR-REG-04"]), "an uncovered requirement passed"
    a = sample_draft_answer()
    a["tickets"][0]["acceptance_criteria"][0]["covers"] = []
    assert "No acceptance criterion proves NFR-OPS-01" in problems(a, ["TR-01", "NFR-OPS-01"]), "an unproved requirement passed"
    a = sample_draft_answer()
    a["links"][0]["ticket"] = "WI-999"
    assert "WI-999" in problems(a, ["TR-01", "NFR-OPS-01"]), "a link to a missing ticket passed"
    a = sample_draft_answer()
    a["tickets"][0]["requirements"] = ["NFR-OPS-01", "FR-NOPE-01"]
    assert problems(a, ["TR-01", "NFR-OPS-01"]) != "", "an unknown requirement passed"
    a = sample_draft_answer()
    a["links"][0]["criteria"] = [{"id": "AC-9", "covers": ["TR-01"]}]
    assert "AC-9 needs a criterion" in problems(a, ["TR-01", "NFR-OPS-01"]), "a new criterion without text passed"
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'WI-001'")
    assert "in progress" in problems(answer, ["TR-01", "NFR-OPS-01"]), "a link to an in-progress ticket passed"


def test_drafts_accepting_links_existing_tickets_and_adds_new_ones_as_to_do_all_or_nothing(draft_fixture):
    db, id, _ = draft_fixture
    add_requirement(db, id, {"id": "NFR-OPS-01", "kind": "non-functional", "text": "Alert on outage."})
    draft = queue_draft(db, id, ["TR-01", "nfr-ops-01"], "Keep it small.")
    assert raises_value_error(accept_draft, db, draft, id) is not None, "a queued draft was accepted"
    set_draft_status(db, draft, "ready", {"result": json.dumps({"answer": sample_draft_answer()})})
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'WI-001'")
    before = int(fetch_value(db, "SELECT COUNT(*) FROM tickets"))
    assert raises_value_error(accept_draft, db, draft, id) is not None, "accepted while the linked ticket is in progress"
    assert int(fetch_value(db, "SELECT COUNT(*) FROM tickets")) == before, "a refused accept left a ticket behind"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'WI-001'")
    created = accept_draft(db, draft, id)
    assert len(created) == 1 and created[0].startswith("S-"), "new ticket key: " + ",".join(created)
    new = load_ticket(db, created[0])
    spec = ticket_spec(new)
    assert new["status"] == "todo" and new["summary"] == "Uptime alerting" and new["epic"] == "E01" and new["priority"] == "should", "new ticket fields"
    assert item_requirement_ids(spec) == ["NFR-OPS-01"] and criterion_covers(spec["acceptance_criteria"][0]) == ["NFR-OPS-01"], "new ticket requirements"
    assert ticket_dependencies(new) == ["WI-001"], "new ticket dependencies"
    linked = ticket_spec(load_ticket(db, "WI-001"))
    assert "TR-01" in item_requirement_ids(linked), "link did not add the requirement"
    ac2 = [ac for ac in linked["acceptance_criteria"] if ac["id"] == "AC-2"][0]
    assert criterion_covers(ac2) == ["TR-01"] and ac2["criterion"] == "Given x, when y, then z.", "link did not extend AC-2: " + json.dumps(ac2)
    row = load_draft(db, draft, id)
    assert row["status"] == "accepted" and created[0] in row["created_keys"], "draft not marked accepted"
    coverage = requirement_coverage(requirement_catalogue(db, id), fetch_all(db, "SELECT ticket_key, status, spec FROM tickets"))
    assert coverage["TR-01"]["state"] == "todo" and coverage["NFR-OPS-01"]["state"] == "todo", "coverage did not pick up the draft"
    assert raises_value_error(discard_draft, db, draft, id) is not None, "an accepted draft was discarded"
    for ids, note in (([], ""), (["FR-NOPE-01"], "")):
        assert raises_value_error(queue_draft, db, id, ids, note) is not None, "bad draft request accepted"


def test_drafts_the_agent_runs_read_only_and_the_runner_drafts_while_a_ticket_agent_works(draft_fixture, monkeypatch):
    db, id, base = draft_fixture
    argv = draft_command({"agent_bin": "agent", "repo_path": "/repo"}, "/d/7/context.md", "")
    joined = " ".join(argv)
    assert "--mode plan" in joined and "--workspace /repo" in joined and "--add-dir /d/7" in joined, "draft command: " + joined
    assert "--force" not in argv and "--sandbox" not in argv, "draft agent may write: " + joined
    add_requirement(db, id, {"id": "NFR-OPS-01", "kind": "non-functional", "text": "Alert on outage."})
    answer = {"value": json.dumps({"type": "result", "result": "```json\n" + json.dumps(sample_draft_answer()) + "\n```"})}
    monkeypatch.setenv("AGENT_BIN", str(base / "fake-agent"))
    # The detached shell line is captured, never run. Its stdout redirect is where the test puts the answer.
    shells: list[str] = []
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if kwargs.get("shell"):
            shells.append(cmd)
            words = shlex.split(cmd.split(" < /dev/null")[0])
            output = words[words.index(">") + 1]
            with open(output, "w", encoding="utf-8") as handle:
                handle.write(answer["value"])
            return types.SimpleNamespace(stdout="4242\n", stderr="", returncode=0)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(drafts.subprocess, "run", fake_run)
    alive = {"value": True}
    monkeypatch.setattr(drafts, "pid_matches", lambda pid, needle: alive["value"] and pid == 4242 and needle == "fake-agent")
    monkeypatch.setattr(drafts, "stop_process", lambda pid: pytest.fail("a draft agent was stopped"))

    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'WI-003'")
    draft = queue_draft(db, id, ["TR-01", "NFR-OPS-01"], "Group them.")
    assert "started" in draft_once(db), "queued draft not started"
    assert load_draft(db, draft, id)["status"] == "running", "draft not running"
    context = (base / "drafts" / str(draft) / "context.md").read_text()
    assert "NFR-OPS-01" in context and "Group them." in context and "WI-003 | in_progress" in context and "Answer format" in context, "context file incomplete"
    assert "running" in draft_once(db), "a live draft agent was not left running"
    shell = shells[-1]
    assert "env -u GH_TOKEN nohup" in shell and "-p --mode plan" in shell and shell.endswith(" & echo $!"), "shell line: " + shell
    assert shlex.quote(str(base / "fake-agent")) in shell, "fake agent not the one started"
    alive["value"] = False
    draft_once(db)
    row = load_draft(db, draft, id)
    assert row["status"] == "ready", "draft ended " + row["status"] + ": " + row["error"]
    assert load_ticket(db, "WI-003")["status"] == "in_progress", "the ticket agent row was touched"
    assert len(list_tickets(db, id)) == 3, "a draft added tickets before it was accepted"
    answer["value"] = json.dumps({"type": "result", "result": "No JSON here."})
    second = queue_draft(db, id, ["FR-REG-04"], "")
    alive["value"] = True
    draft_once(db)
    alive["value"] = False
    draft_once(db)
    assert load_draft(db, second, id)["status"] == "failed", "a bad answer did not fail the draft"
    retry_draft(db, second, id)
    assert load_draft(db, second, id)["status"] == "queued", "retry did not queue"
    discard_draft(db, second, id)
    assert load_draft(db, second, id)["status"] == "discarded", "discard"


def test_requirements_page_add_edit_queue_a_draft_and_accept_it_signed_in_only(draft_fixture):
    """The data steps of the page test. Login, CSRF and the HTML are the API's tests."""
    db, id, _ = draft_fixture
    assert add_requirement(db, id, {"kind": "non-functional", "area": "OPS", "priority": "must", "text": "Alert <script>x</script> on outage."}) == "NFR-OPS-01"
    assert requirement_catalogue(db, id)["NFR-OPS-01"]["text"] == "Alert <script>x</script> on outage.", "text not stored as given"
    assert raises_value_error(add_requirement, db, id, {"kind": "functional", "id": "FR-REG-04", "text": "dup"}) == "FR-REG-04 is already a requirement.", \
        "duplicate not refused"
    update_requirement(db, id, "NFR-OPS-01", {"kind": "constraint", "text": "Page on outage."})
    assert requirement_catalogue(db, id)["NFR-OPS-01"]["text"] == "Page on outage.", "edit not stored"
    draft = queue_draft(db, id, ["TR-01", "NFR-OPS-01"], "One ticket please.")
    row = load_draft(db, draft, id)
    assert row["status"] == "queued" and row["note"] == "One ticket please.", "queued draft not stored"
    assert set(open_draft_requirement_ids(db, id)) == {"TR-01", "NFR-OPS-01"}, "requirement not marked as in a draft"
    plan = {"summary": "Plan <b>x</b>", "links": [{"ticket": "WI-001", "reason": "fits", "requirements": ["TR-01"], "criteria": []}],
            "tickets": [draft_ticket_input(sample_draft_answer()["tickets"][0])]}
    db.execute("UPDATE drafts SET status = 'ready', result = :r", {"r": json.dumps({"answer": sample_draft_answer(), "plan": plan})})
    assert draft_ticket_input(sample_draft_answer()["tickets"][0])["summary"] == "Uptime alerting", "ready draft ticket title"
    accept_draft(db, int(fetch_value(db, "SELECT id FROM drafts")), id)
    assert int(fetch_value(db, "SELECT COUNT(*) FROM tickets WHERE ticket_key LIKE 'S-%'")) == 1, "accept did not add the ticket"
    message = raises_value_error(delete_requirement, db, id, "TR-01") or ""
    assert "TR-01 is delivered by WI-001" in message, "delete of a used requirement not refused: " + message
