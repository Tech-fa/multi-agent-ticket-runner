"""tests/run.php tests whose subject is src/tickets.php."""

from __future__ import annotations

import pytest

import json
import os
from pathlib import Path

from _core_fixtures import (  # noqa: F401 - project_storage is an autouse fixture
    count,
    project_storage,
    raises_value_error,
    row,
    sample_evidence,
    sample_work_items,
)

from ticket_runner.config import app_root
from ticket_runner.db import fetch_value, memory_db
from ticket_runner.services.projects import create_project, project_parallel, running_project_ids, set_project_parallel, set_project_runner
from ticket_runner.services.tickets import (
    claim_next_ticket,
    clean_max_minutes,
    create_ticket_from_form,
    create_todo_ticket,
    delete_attachment,
    delete_ticket,
    find_attachment,
    list_tickets,
    load_ticket,
    move_ticket,
    order_column,
    parse_report_args,
    report_ticket,
    requeue_ticket,
    return_quiet_ticket,
    save_ticket_edit,
    store_attachment,
    ticket_input_from_post,
    ticket_input_from_row,
    ticket_max_minutes,
    stop_running_ticket,
    update_ticket,
)
from ticket_runner.services.workitems import (
    criterion_covers,
    dependency_blockers,
    import_work_items,
    item_requirement_ids,
    parse_work_items_json,
    ticket_spec,
)
from ticket_runner.services.tickets import next_ready_ticket


def test_creating_a_ticket_stores_a_numbered_to_do_row():
    db = memory_db()
    first = create_todo_ticket(db, "  Fix  login\n", "Line one\n\nLine two")
    second = create_todo_ticket(db, "Second", "", "T")
    assert first["ticket_key"] == "T-1", "first key " + first["ticket_key"]
    assert first["summary"] == "Fix login", "title was not trimmed"
    assert first["description"] == "Line one\n\nLine two", "description was not kept"
    saved = row(db, "T-1")
    assert saved["status"] == "todo", "status should be todo"
    assert saved["help_note"] == "" and saved["pr_urls"] == "" and saved["evidence"] == "", "done fields should start empty"
    assert second["ticket_key"] == "T-2", "second key " + second["ticket_key"]
    assert count(db, "SELECT COUNT(*) FROM tickets") == 2, "row count"


def test_creating_a_ticket_stores_nothing_when_the_title_is_empty_or_too_long():
    db = memory_db()
    for title in ("   ", "a" * 251):
        assert raises_value_error(create_todo_ticket, db, title, "") is not None, "bad title was accepted: " + title[:20]
    assert raises_value_error(create_todo_ticket, db, "Ok", "body", "1bad") is not None, "bad prefix was accepted"
    assert count(db, "SELECT COUNT(*) FROM tickets") == 0, "row stored"
    assert int(fetch_value(db, "SELECT n FROM ticket_seq") or 0) == 0, "sequence moved"


def test_claim_returns_nothing_while_a_ticket_is_in_progress():
    db = memory_db()
    create_todo_ticket(db, "Busy", "")
    create_todo_ticket(db, "Waiting", "")
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'T-1'")
    assert claim_next_ticket(db) is None, "claim should refuse while one is in progress"
    assert row(db, "T-2")["status"] == "todo", "waiting ticket was claimed"


def test_claim_marks_the_oldest_todo_ticket_in_progress():
    db = memory_db()
    create_todo_ticket(db, "Newer", "")
    create_todo_ticket(db, "Older", "")
    db.execute("UPDATE tickets SET created_at = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'T-2'")
    claimed = claim_next_ticket(db)
    assert claimed is not None and claimed["ticket_key"] == "T-2", "oldest ticket was not claimed"
    assert row(db, "T-2")["status"] == "in_progress", "claimed ticket is not in progress"
    assert row(db, "T-1")["status"] == "todo", "newer ticket was also claimed"
    assert claim_next_ticket(db) is None, "a second claim should wait"


def test_started_projects_run_only_their_own_tickets():
    # The run_ticket_once, review_once and draft_once checks are in test_runner.py.
    db = memory_db()
    assert raises_value_error(set_project_runner, db, 99999, True) is not None, "an unknown project was started"

    alpha = create_project(db, "Alpha", "", "main", "", "A")
    beta = create_project(db, "Beta", "", "main", "", "B")
    alpha_id = int(alpha["id"])
    beta_id = int(beta["id"])
    create_todo_ticket(db, "Alpha work", "", "A", alpha_id)
    create_todo_ticket(db, "Beta work", "", "B", beta_id)
    db.execute("UPDATE tickets SET created_at = '2019-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'")

    assert claim_next_ticket(db, running_project_ids(db)) is None, "a stopped runner claimed work"
    assert row(db, "A-1")["status"] == "todo" and row(db, "B-2")["status"] == "todo", "a stopped run changed a ticket"

    older = claim_next_ticket(db)
    assert older is not None and older["ticket_key"] == "B-2", "a one-shot claim ignored the older ticket"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-2'")

    set_project_runner(db, alpha_id, True)
    claimed = claim_next_ticket(db, running_project_ids(db))
    assert claimed is not None and claimed["ticket_key"] == "A-1", "the started project was not claimed"
    assert row(db, "B-2")["status"] == "todo", "the stopped project was claimed"

    set_project_runner(db, beta_id, True)
    other = claim_next_ticket(db, running_project_ids(db))
    assert other is not None and other["ticket_key"] == "B-2", "the other started project did not get its own ticket"
    assert row(db, "A-1")["status"] == "in_progress", "the first project was claimed again"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-2'")

    # In the PHP test review_once approves A-1 here.
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'A-1'")

    set_project_runner(db, alpha_id, False)
    set_project_runner(db, beta_id, True)
    assert running_project_ids(db) == [beta_id], "stopping one project stopped the other"
    nxt = claim_next_ticket(db, running_project_ids(db))
    assert nxt is not None and nxt["ticket_key"] == "B-2", "the newly started project was not claimed"
    assert row(db, "A-1")["status"] == "done", "the stopped project was claimed"


def test_report_rejects_a_ticket_that_is_not_in_progress():
    db = memory_db()
    create_todo_ticket(db, "Queued", "")
    threw = raises_value_error(report_ticket, db, "T-1", "done", ["https://github.com/org/repo/pull/1"], "", sample_evidence())
    assert threw is not None, "todo ticket was reported"
    assert row(db, "T-1")["status"] == "todo", "rejected report changed the row"


def test_report_done_requires_a_pull_request_and_passing_evidence():
    db = memory_db()
    create_todo_ticket(db, "Fix export", "")
    claim_next_ticket(db)
    for urls, note, evidence in (
        ([], "", sample_evidence()),
        (["https://github.com/org/repo/pull/10"], "", ""),
        (["https://github.com/org/repo/pull/10"], "", "Command: php tests/run.php\nResult: exit 1\nOutput:\nno\n"),
    ):
        assert raises_value_error(report_ticket, db, "T-1", "done", urls, note, evidence) is not None, "bad done was accepted"
    assert row(db, "T-1")["status"] == "in_progress", "rejected done changed the row"
    evidence = sample_evidence()
    report_ticket(db, "T-1", "done", ["https://github.com/org/repo/pull/10"], "", evidence)
    saved = row(db, "T-1")
    assert saved["status"] == "in_review", "status was not in review"
    assert saved["review_epoch"] != "", "review period did not start"
    assert int(saved["claim_boost"]) == 0, "a fresh review should not jump the queue"
    assert saved["pr_urls"] == "https://github.com/org/repo/pull/10", "pr url was not stored"
    assert saved["evidence"] == evidence.strip(), "evidence was not stored"
    assert saved["help_note"] == "", "help note should be empty on done"


def test_report_need_help_requires_a_note_and_clears_evidence():
    db = memory_db()
    create_todo_ticket(db, "Unclear rule", "")
    claim_next_ticket(db)
    assert raises_value_error(report_ticket, db, "T-1", "need_help", [], "   ") is not None, "blank note was accepted"
    report_ticket(db, "T-1", "need_help", ["https://github.com/org/repo/pull/1"], "Which service owns this setting?")
    saved = row(db, "T-1")
    assert saved["status"] == "need_help", "status was not need_help"
    assert saved["help_note"] == "Which service owns this setting?", "note was not stored"
    assert saved["pr_urls"] == "" and saved["evidence"] == "", "done fields should be empty on need_help"
    assert saved["blocked_from"] == "in_progress", "blocked_from should record implementation"


def test_requeue_moves_need_help_back_to_todo_and_keeps_the_note_and_answer():
    db = memory_db()
    create_todo_ticket(db, "Blocked", "")
    create_todo_ticket(db, "Finished", "")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Which table?' WHERE ticket_key = 'T-1'")
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'T-2'")
    requeue_ticket(db, "T-1", "Use orders")
    saved = row(db, "T-1")
    assert saved["status"] == "todo", "should be todo"
    assert "Which table?" in saved["help_note"] and saved["help_note"].endswith("\n\nDetails: Use orders"), "note and answer kept"
    assert saved["blocked_from"] == "", "blocked_from clears when the ticket leaves need_help"
    assert raises_value_error(requeue_ticket, db, "T-2", "") is not None, "done ticket must not requeue"


def test_report_arguments_accept_the_test_command_and_repeated_pull_request_urls():
    args = parse_report_args([
        "report.php",
        "--key", "T-1",
        "--status", "done",
        "--pr", "https://github.com/org/repo/pull/1",
        "--test-cmd", "php tests/run.php",
    ])
    assert args["key"] == "T-1" and args["status"] == "done", "key or status mismatch"
    assert args["pr"] == ["https://github.com/org/repo/pull/1"], "pr mismatch"
    assert args["test_cmd"] == "php tests/run.php", "test command mismatch"
    threw = raises_value_error(parse_report_args, ["report.php", "--key", "T-1", "--status", "done", "--evidence", "fake"])
    assert threw is not None, "evidence text must not be an argument"


def test_saving_a_ticket_can_change_its_fields_and_dependencies_and_refuses_a_cycle():
    db = memory_db()
    import_work_items(db, sample_work_items())
    before = row(db, "WI-002")
    save_ticket_edit(db, "WI-002", ticket_input_from_row(before))
    assert row(db, "WI-002")["spec"] == before["spec"], "unchanged save rewrote the spec"

    base = ticket_input_from_row(row(db, "WI-001"))
    base["provides"] = "A repo and CI."
    save_ticket_edit(db, "WI-001", base)
    inp = ticket_input_from_row(row(db, "WI-003"))
    inp["summary"] = "Vault 2"
    inp["goal"] = "Tokens stay put"
    inp["epic"] = "E01"
    inp["phase"] = "2"
    inp["priority"] = "should"
    inp["estimate"] = "2.5"
    inp["depends_on"] = ["WI-001"]
    inp["criteria"][0]["criterion"] = "Given a token, when stored, then it round-trips."
    inp["why"] = "Later items need a vault."
    save_ticket_edit(db, "WI-003", inp)
    saved = row(db, "WI-003")
    assert saved["summary"] == "Vault 2" and saved["epic"] == "E01" and int(saved["phase"]) == 2, "columns were not saved"
    assert saved["priority"] == "should" and float(saved["estimate_days"]) == 2.5 and saved["depends_on"] == "WI-001", \
        "estimate or dependency was not saved"
    assert saved["status"] == "todo", "edit changed the status"
    spec = ticket_spec(saved)
    assert isinstance(spec, dict) and spec["goal"] == "Tokens stay put" \
        and spec["acceptance_criteria"][0]["criterion"] == "Given a token, when stored, then it round-trips.", "spec was not saved"
    builds = spec["context"]["builds_on"][0]
    assert builds.get("id") == "WI-001" and builds.get("provides") == "A repo and CI.", "new dependency did not copy what it provides"
    keep = ticket_input_from_row(row(db, "WI-002"))
    keep["description"] = "L1 detectors."
    save_ticket_edit(db, "WI-002", keep)
    assert ticket_spec(row(db, "WI-002"))["context"]["builds_on"][0].get("provides") == "A repo and CI.", "existing builds-on note was replaced"
    needed = ticket_spec(row(db, "WI-001"))["context"].get("needed_by", [])
    assert "WI-003" in [str(e["id"]) for e in needed], "the dependency was not told it is needed"

    cycle = ticket_input_from_row(row(db, "WI-001"))
    cycle["depends_on"] = ["WI-002"]
    message = raises_value_error(save_ticket_edit, db, "WI-001", cycle)
    assert message is not None and "cycle" in message, "a dependency cycle was saved"
    assert row(db, "WI-001")["depends_on"] == "", "rejected cycle changed the dependency"

    self_dep = ticket_input_from_row(row(db, "WI-003"))
    self_dep["depends_on"] = ["WI-003"]
    assert raises_value_error(save_ticket_edit, db, "WI-003", self_dep) is not None, "a ticket was allowed to depend on itself"

    claim_next_ticket(db)
    threw = raises_value_error(save_ticket_edit, db, "WI-001", ticket_input_from_row(row(db, "WI-001")))
    assert threw is not None and row(db, "WI-001")["summary"] == "Scaffold", "in-progress ticket was edited"


def test_deleting_a_ticket_removes_its_files_and_dependency_links(tmp_path):
    db = memory_db()
    import_work_items(db, sample_work_items())
    directory = str(tmp_path / "files")
    os.makedirs(directory)
    source = directory + "/source.txt"
    Path(source).write_text("notes\n")
    saved = store_attachment(db, "WI-003", "notes.txt", source, directory)
    affected = delete_ticket(db, "WI-003", directory)
    assert affected == [], "a ticket with no dependents was reported: " + ",".join(affected)
    gone = False
    try:
        row(db, "WI-003")
    except RuntimeError:
        gone = True
    assert gone, "deleted ticket remained"
    assert not os.path.isfile(directory + "/" + saved["stored_name"]), "deleted file remained"
    assert count(db, "SELECT COUNT(*) FROM attachments") == 0, "attachment row remained"

    affected = delete_ticket(db, "WI-001", directory)
    assert affected == ["WI-002"], "dependent was not unlinked: " + ",".join(affected)
    left = row(db, "WI-002")
    assert left["depends_on"] == "", "dependency column was kept"
    builds = (ticket_spec(left).get("context") or {}).get("builds_on", [{"id": "WI-001"}])
    assert builds == [] or "WI-001" not in [b.get("id") for b in builds], "builds-on link was kept"

    claim_next_ticket(db)
    threw = raises_value_error(delete_ticket, db, "WI-002", directory)
    assert threw is not None and row(db, "WI-002")["status"] == "in_progress", "in-progress ticket was deleted"


def test_reordering_to_do_tickets_changes_which_one_is_claimed():
    db = memory_db()
    create_todo_ticket(db, "First", "")
    create_todo_ticket(db, "Second", "")
    create_todo_ticket(db, "Third", "")
    move_ticket(db, "T-3", "place", 1)
    move_ticket(db, "T-2", "up")
    keys = [str(t["ticket_key"]) for t in order_column(list_tickets(db), "todo")]
    assert keys == ["T-3", "T-2", "T-1"], "board order " + ",".join(keys)
    claimed = claim_next_ticket(db)
    assert claimed is not None and claimed["ticket_key"] == "T-3", "reordered ticket was not claimed"
    assert row(db, "T-3")["queue_order"] is None, "claimed ticket kept its position"

    db.execute("UPDATE tickets SET status = 'done', queue_order = NULL, updated_at = '2026-02-01T00:00:00+00:00' WHERE ticket_key = 'T-1'")
    db.execute("UPDATE tickets SET status = 'done', queue_order = NULL, updated_at = '2026-03-01T00:00:00+00:00' WHERE ticket_key = 'T-2'")
    move_ticket(db, "T-1", "up")
    done = [str(t["ticket_key"]) for t in order_column([t for t in list_tickets(db) if t["status"] == "done"], "done")]
    assert done == ["T-1", "T-2"], "done order " + ",".join(done)

    db.execute("UPDATE tickets SET claim_boost = 9, status = 'todo', queue_order = NULL WHERE ticket_key = 'T-2'")
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'T-1'")
    message = raises_value_error(move_ticket, db, "T-2", "down")
    assert message is not None and "Review feedback" in message, "review feedback was moved behind the queue"


def test_an_unchanged_save_keeps_every_work_item_in_a_full_backlog():
    db = memory_db()
    path = Path(__file__).resolve().parent / "fixtures" / "sample-work-items.json"
    import_work_items(db, parse_work_items_json(Path(path).read_text(encoding="utf-8")))
    for before in list_tickets(db):
        save_ticket_edit(db, str(before["ticket_key"]), ticket_input_from_row(before))
        after = row(db, str(before["ticket_key"]))
        assert after["spec"] == before["spec"], before["ticket_key"] + " spec changed on an unchanged save"
        assert after["depends_on"] == before["depends_on"], before["ticket_key"] + " dependencies changed"


def test_edit_changes_the_title_and_details_and_refuses_an_in_progress_ticket():
    db = memory_db()
    create_todo_ticket(db, "Old title", "Old details")
    update_ticket(db, "T-1", "  New   title", "New details\n")
    saved = row(db, "T-1")
    assert saved["summary"] == "New title", "title was not updated"
    assert saved["description"] == "New details", "details were not updated"
    assert saved["status"] == "todo", "edit changed the status"
    claim_next_ticket(db)
    assert raises_value_error(update_ticket, db, "T-1", "Nope", "") is not None, "in-progress ticket was edited"
    assert row(db, "T-1")["summary"] == "New title", "rejected edit changed the title"


def test_attachments_are_stored_for_an_editable_ticket_and_refused_while_in_progress(tmp_path):
    db = memory_db()
    directory = str(tmp_path / "files")
    os.makedirs(directory)
    source = directory + "/source.txt"
    Path(source).write_text("hello attachment\n")
    create_todo_ticket(db, "With a file", "")
    saved = store_attachment(db, "T-1", "../notes.txt", source, directory)
    assert saved["filename"] == "notes.txt", "filename was not cleaned"
    assert os.path.isfile(directory + "/" + saved["stored_name"]), "file was not copied"
    found = find_attachment(db, saved["id"], directory)
    assert found is not None and "hello attachment" in Path(found["path"]).read_text(), "file could not be read back"
    claim_next_ticket(db)
    assert raises_value_error(store_attachment, db, "T-1", "other.txt", source, directory) is not None, "in-progress ticket accepted a file"
    db.execute("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'T-1'")
    delete_attachment(db, saved["id"], directory)
    assert not os.path.isfile(directory + "/" + saved["stored_name"]), "file was left behind"
    assert find_attachment(db, saved["id"], directory) is None, "row was left behind"


def test_claim_waits_for_dependencies_and_keeps_file_order():
    db = memory_db()
    import_work_items(db, sample_work_items())
    first = claim_next_ticket(db)
    assert first is not None and first["ticket_key"] == "WI-001", "first claim " + (first or {}).get("ticket_key", "none")
    report_ticket(db, "WI-001", "need_help", [], "blocked")
    second = claim_next_ticket(db)
    assert second is not None and second["ticket_key"] == "WI-003", "WI-002 ran before its dependency was done"
    report_ticket(db, "WI-003", "done", ["https://github.com/o/r/pull/3"], "", sample_evidence())
    assert row(db, "WI-003")["status"] == "in_review", "a reported pull request should wait in review"
    assert dependency_blockers({"depends_on": "WI-003"}, {"WI-003": "in_review"}) == {"WI-003": "in_review"}, "in review counted as done"
    assert claim_next_ticket(db) is None, "a ticket ran while its dependency was need_help"
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'")
    third = claim_next_ticket(db)
    assert third is not None and third["ticket_key"] == "WI-002", "dependent did not run after its dependency was done"
    assert dependency_blockers({"depends_on": "WI-001,WI-009"}, {"WI-001": "done"}) == {"WI-009": "missing"}, "missing dependency not reported"
    assert next_ready_ticket([{"ticket_key": "T-1", "depends_on": ""}], {}) is not None, "plain ticket was held"


def test_add_ticket_the_full_form_saves_requirements_and_what_each_criterion_proves_and_edits_keep_them(tmp_path):
    db = memory_db()
    directory = tmp_path / "addform"
    directory.mkdir()
    id = int(create_project(db, "Shop", os.path.realpath(directory), "main", "", "S")["id"])
    db.execute(
        "INSERT INTO work_item_meta (project_id, meta_key, value) VALUES (:p, 'requirements', :v)",
        {"p": id, "v": json.dumps({"FR-REG-04": {"text": "Register a customer"}, "NFR-SEC-01": {"text": "Encrypt at rest"}})},
    )
    post = {
        "summary": "Customer form", "description": "Build it.", "requirements": "fr-reg-04\nNFR-SEC-01",
        "ac_id": ["AC-1", ""], "ac_criterion": ["Saves a customer", ""], "ac_verification": ["Cypress", ""],
        "ac_threshold": ["passes", ""], "ac_covers": ["FR-REG-04", ""],
    }
    key = create_ticket_from_form(db, ticket_input_from_post(post), "S", id)
    saved = load_ticket(db, key)
    spec = ticket_spec(saved)
    assert saved["status"] == "todo" and saved["summary"] == "Customer form", "ticket not created"
    assert item_requirement_ids(spec) == ["FR-REG-04", "NFR-SEC-01"], "requirements not saved"
    assert criterion_covers(spec["acceptance_criteria"][0]) == ["FR-REG-04"], "covers not saved"
    inp = ticket_input_from_row(saved)
    assert inp["criteria"][0]["covers"] == "FR-REG-04", "covers not shown in the editor"
    save_ticket_edit(db, key, inp)
    assert criterion_covers(ticket_spec(load_ticket(db, key))["acceptance_criteria"][0]) == ["FR-REG-04"], "editing dropped covers"
    before = count(db, "SELECT COUNT(*) FROM tickets")
    for bad in ({"requirements": "FR-NOPE-01"}, {"ac_covers": ["NFR-OPS-09", ""]}):
        accepted = raises_value_error(create_ticket_from_form, db, ticket_input_from_post({**post, **bad}), "S", id) is None
        assert not accepted, "bad input was accepted"
    assert count(db, "SELECT COUNT(*) FROM tickets") == before, "a refused form left a ticket behind"


def test_a_project_runs_several_independent_tickets_up_to_its_limit():
    db = memory_db()
    id = int(create_project(db, "Shop", "", "main", "", "S")["id"])
    assert raises_value_error(set_project_parallel, db, id, "9") is not None, "a limit above 8 was accepted"
    set_project_parallel(db, id, "2")
    assert project_parallel(db, id) == 2, "limit was not stored"
    create_todo_ticket(db, "First", "", "S", id)
    create_todo_ticket(db, "Needs the first", "", "S", id)
    create_todo_ticket(db, "Independent", "", "S", id)
    db.execute("UPDATE tickets SET depends_on = 'S-1' WHERE ticket_key = 'S-2'")
    first = claim_next_ticket(db, [id])
    assert first is not None and first["ticket_key"] == "S-1", "the first ticket was not claimed"
    second = claim_next_ticket(db, [id])
    assert second is not None and second["ticket_key"] == "S-3", "a free slot ran the dependent ticket: " + json.dumps(second)
    assert claim_next_ticket(db, [id]) is None, "a third ticket ran past the limit"
    assert row(db, "S-2")["status"] == "todo", "the dependent ticket was claimed"
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'S-1'")
    third = claim_next_ticket(db, [id])
    assert third is not None and third["ticket_key"] == "S-2", "the dependent ticket did not run after its dependency finished"


def test_a_ticket_can_set_its_own_run_limit(monkeypatch):
    # The agent_check lines belong to watchdog.py.
    assert clean_max_minutes("") is None and clean_max_minutes(" 180 ") == 180, "clean limit"
    for bad in ("0", "1441", "1.5", "abc", "-5"):
        assert raises_value_error(clean_max_minutes, bad) is not None, "accepted " + bad
    monkeypatch.setenv("WATCHDOG_MAX_MINUTES", "45")
    assert ticket_max_minutes({"max_minutes": 180}) == 180, "own limit ignored"
    assert ticket_max_minutes({"max_minutes": None}) == 45 and ticket_max_minutes({}) == 45, "default limit"

    db = memory_db()
    t = create_todo_ticket(db, "Long fix", "Fix the build.")
    save_ticket_edit(db, t["ticket_key"], {"summary": "Long fix", "description": "Fix the build.", "max_minutes": "180"})
    assert int(load_ticket(db, t["ticket_key"])["max_minutes"]) == 180, "limit not saved"
    assert ticket_input_from_row(load_ticket(db, t["ticket_key"]))["max_minutes"] == "180", "limit not shown"
    save_ticket_edit(db, t["ticket_key"], {"summary": "Long fix", "description": "Fix the build."})
    assert int(load_ticket(db, t["ticket_key"])["max_minutes"]) == 180, "a form without the field cleared it"
    save_ticket_edit(db, t["ticket_key"], {"summary": "Long fix", "description": "Fix the build.", "max_minutes": ""})
    assert load_ticket(db, t["ticket_key"])["max_minutes"] is None, "blank did not clear it"


def test_a_bug_can_reference_the_ticket_it_is_in():
    # bug_reference and bug_prompt_block (the log and prompt half) are in test_runner.py and test_agent.py.
    db = memory_db()
    orig = create_todo_ticket(db, "Add hazards", "Hazard register.")
    other = create_todo_ticket(db, "Other project ticket", "x", "T", 9)
    bug = create_todo_ticket(db, "Bug in hazards", "Saving fails.")
    save_ticket_edit(db, bug["ticket_key"], {"summary": "Bug in hazards", "description": "Saving fails.", "bug_of": orig["ticket_key"]})
    assert load_ticket(db, bug["ticket_key"])["bug_of"] == orig["ticket_key"], "bug_of not saved"
    assert ticket_input_from_row(load_ticket(db, bug["ticket_key"]))["bug_of"] == orig["ticket_key"], "bug_of not shown"
    save_ticket_edit(db, bug["ticket_key"], {"summary": "Bug in hazards", "description": "Saving fails."})
    assert load_ticket(db, bug["ticket_key"])["bug_of"] == orig["ticket_key"], "a form without the field cleared it"
    for bad in (bug["ticket_key"], other["ticket_key"], "T-999"):
        accepted = raises_value_error(save_ticket_edit, db, bug["ticket_key"],
                                      {"summary": "Bug in hazards", "description": "Saving fails.", "bug_of": bad}) is None
        assert not accepted, "accepted bug_of " + bad



def test_test_needs_are_checked_and_ordered():
    from ticket_runner.services.tickets import clean_test_needs

    assert clean_test_needs(["mobile", "Browser", "browser"]) == ["browser", "mobile"]
    assert clean_test_needs("desktop, browser") == ["browser", "desktop"]
    assert clean_test_needs("") == [] and clean_test_needs(None) == []
    with pytest.raises(ValueError, match="not teleport"):
        clean_test_needs(["browser", "teleport"])


def _todo_keys(db):
    todos = [t for t in list_tickets(db) if t["status"] == "todo"]
    return [str(t["ticket_key"]) for t in order_column(todos, "todo")]


def test_requeue_puts_a_ticket_before_the_to_do_tickets_that_depend_on_it():
    db = memory_db()
    create_todo_ticket(db, "Foundation", "")
    create_todo_ticket(db, "Uses foundation", "")
    create_todo_ticket(db, "Also uses foundation", "")
    db.execute("UPDATE tickets SET depends_on = 'T-1' WHERE ticket_key IN ('T-2', 'T-3')")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Need a table name.' WHERE ticket_key = 'T-1'")
    move_ticket(db, "T-3", "place", 1)
    assert _todo_keys(db) == ["T-3", "T-2"], "setup order " + ",".join(_todo_keys(db))
    requeue_ticket(db, "T-1", "Use orders")
    keys = _todo_keys(db)
    assert keys[0] == "T-1", "a ticket every other to-do ticket depends on sat at " + ",".join(keys)
    assert keys.index("T-1") < keys.index("T-2") and keys.index("T-1") < keys.index("T-3"), \
        "dependents sat ahead of their dependency: " + ",".join(keys)


def test_requeue_places_a_ticket_by_priority_among_the_to_do_column():
    db = memory_db()
    create_todo_ticket(db, "Should land", "")
    create_todo_ticket(db, "Could wait", "")
    create_todo_ticket(db, "Must ship", "")
    db.execute("UPDATE tickets SET priority = 'should' WHERE ticket_key = 'T-1'")
    db.execute("UPDATE tickets SET priority = 'could' WHERE ticket_key = 'T-2'")
    db.execute("UPDATE tickets SET priority = 'must' WHERE ticket_key = 'T-3'")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Which colour?' WHERE ticket_key = 'T-3'")
    move_ticket(db, "T-2", "place", 1)
    requeue_ticket(db, "T-3", "Blue.")
    keys = _todo_keys(db)
    assert keys[0] == "T-3", "must ticket was not placed by priority: " + ",".join(keys)


def test_requeue_places_a_ticket_after_the_to_do_tickets_it_depends_on():
    db = memory_db()
    create_todo_ticket(db, "Needs both", "")
    create_todo_ticket(db, "First piece", "")
    create_todo_ticket(db, "Second piece", "")
    db.execute("UPDATE tickets SET depends_on = 'T-2,T-3' WHERE ticket_key = 'T-1'")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Need the API.' WHERE ticket_key = 'T-1'")
    requeue_ticket(db, "T-1", "The API is /v2.")
    keys = _todo_keys(db)
    assert keys[-1] == "T-1", "a ticket sat ahead of the to-do tickets it depends on: " + ",".join(keys)
    assert keys.index("T-2") < keys.index("T-1") and keys.index("T-3") < keys.index("T-1"), \
        "dependency order " + ",".join(keys)


def test_stop_and_quiet_return_place_the_ticket_in_to_do_by_dependencies():
    db = memory_db()
    create_todo_ticket(db, "Foundation", "")
    create_todo_ticket(db, "Unrelated", "")
    create_todo_ticket(db, "Later work", "")
    db.execute("UPDATE tickets SET depends_on = 'T-1' WHERE ticket_key = 'T-3'")
    claimed = claim_next_ticket(db)
    assert claimed is not None and claimed["ticket_key"] == "T-1", "claimed " + (claimed or {}).get("ticket_key", "none")
    move_ticket(db, "T-3", "place", 1)
    stop_running_ticket(db, "T-1")
    keys = _todo_keys(db)
    assert keys.index("T-1") < keys.index("T-3"), "stop left the dependency behind its dependent: " + ",".join(keys)

    claimed = claim_next_ticket(db)
    assert claimed is not None and claimed["ticket_key"] == "T-1", "claimed after stop: " + (claimed or {}).get("ticket_key", "none")
    move_ticket(db, "T-3", "place", 1)
    return_quiet_ticket(db, "T-1", "Stopped by the checker.")
    keys = _todo_keys(db)
    assert keys.index("T-1") < keys.index("T-3"), "quiet return left the dependency behind its dependent: " + ",".join(keys)


def test_review_feedback_still_sits_ahead_of_a_requeued_ticket():
    db = memory_db()
    create_todo_ticket(db, "Foundation", "")
    create_todo_ticket(db, "Sent back", "")
    db.execute("UPDATE tickets SET depends_on = 'T-1' WHERE ticket_key = 'T-2'")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Need a name.' WHERE ticket_key = 'T-1'")
    db.execute("UPDATE tickets SET claim_boost = 9 WHERE ticket_key = 'T-2'")
    requeue_ticket(db, "T-1", "Use orders")
    keys = _todo_keys(db)
    assert keys[0] == "T-2", "review feedback lost the front of the queue: " + ",".join(keys)


def test_requeue_puts_a_design_ticket_back_at_the_front_of_to_do():
    db = memory_db()
    create_todo_ticket(db, "Must ship", "")
    create_todo_ticket(db, "Should land", "")
    create_todo_ticket(db, "Design theme", "")
    db.execute("UPDATE tickets SET priority = 'must' WHERE ticket_key = 'T-1'")
    db.execute("UPDATE tickets SET priority = 'should' WHERE ticket_key = 'T-2'")
    db.execute("UPDATE tickets SET kind = 'design', queue_order = -1 WHERE ticket_key = 'T-3'")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'Need a colour.' WHERE ticket_key = 'T-3'")
    requeue_ticket(db, "T-3", "Blue.")
    keys = _todo_keys(db)
    assert keys[0] == "T-3", "a returning design ticket sat at " + ",".join(keys)
