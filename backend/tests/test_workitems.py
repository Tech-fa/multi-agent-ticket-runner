"""tests/run.php tests whose subject is src/workitems.php (and bin/import.php)."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path

from _core_fixtures import (  # noqa: F401 - project_storage is an autouse fixture
    count,
    project_storage,
    raises_value_error,
    row,
    sample_with_requirements,
    sample_work_items,
)

from ticket_runner import coerce
from ticket_runner.config import app_root
from ticket_runner.db import memory_db, open_database
from ticket_runner.services.workitems import (
    acceptance_body_problems,
    branch_changed_files,
    import_cli,
    import_work_items,
    list_epics,
    parse_work_items_json,
    project_skill_problems,
    requirement_body_problems,
    requirement_coverage,
    ticket_acceptance_ids,
    ticket_requirement_ids,
    ticket_spec,
    work_item_meta,
    work_item_prompt_block,
    work_items_problems,
)


def test_work_items_import_with_keys_epics_dependencies_and_metadata():
    db = memory_db()
    result = import_work_items(db, sample_work_items())
    assert result["created"] == ["WI-001", "WI-002", "WI-003"], "created " + json.dumps(result["created"])
    wi2 = row(db, "WI-002")
    assert wi2["status"] == "todo" and wi2["epic"] == "E02" and wi2["depends_on"] == "WI-001", "work item fields"
    assert wi2["work_item_id"] == "WI-002" and int(wi2["sort_order"]) == 1, "id and order"
    assert ticket_acceptance_ids(wi2) == ["AC-1"], "acceptance ids"
    assert len(list_epics(db)) == 2 and list_epics(db)["E02"]["name"] == "Privacy", "epics"
    meta = work_item_meta(db)
    assert meta["project"] == "Demo" and "CI is green." in meta["global_definition_of_done"], "meta"


def test_work_item_re_import_is_idempotent_and_leaves_in_progress_and_done_items_alone():
    db = memory_db()
    import_work_items(db, sample_work_items())
    again = import_work_items(db, sample_work_items())
    assert again["created"] == [] and again["updated"] == [] and len(again["unchanged"]) == 3, "second import changed rows"
    assert count(db, "SELECT COUNT(*) FROM tickets") == 3, "duplicate rows"
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'")
    db.execute("UPDATE tickets SET status = 'need_help', help_note = 'q' WHERE ticket_key = 'WI-003'")
    doc = sample_work_items()
    doc["work_items"][0]["title"] = "Changed"
    doc["work_items"][2]["title"] = "Vault v2"
    del doc["work_items"][1]
    doc["work_items"][1]["depends_on"] = []
    third = import_work_items(db, doc)
    assert third["skipped"] == {"WI-001": "done"}, "done item was not left alone"
    assert row(db, "WI-001")["summary"] == "Scaffold", "done item was changed"
    assert third["updated"] == ["WI-003"] and row(db, "WI-003")["summary"] == "Vault v2", "need_help item was not refreshed"
    assert row(db, "WI-003")["status"] == "need_help" and row(db, "WI-003")["help_note"] == "q", "refresh changed the status or note"
    assert third["missing"] == ["WI-002"], "missing item not reported"


def test_a_bad_work_items_file_imports_nothing():
    def unknown_dependency(d):
        d["work_items"][1]["depends_on"] = ["WI-404"]

    def cycle(d):
        d["work_items"][0]["depends_on"] = ["WI-002"]

    def context_not_an_object(d):
        d["work_items"][0]["context"] = ["a", "b"]

    def glossary_entry_without_definition(d):
        d["glossary"].append({"term": "X"})

    def missing_threshold(d):
        del d["work_items"][0]["acceptance_criteria"][0]["threshold"]

    def unknown_epic(d):
        d["work_items"][2]["epic"] = "E99"

    def bad_id(d):
        d["work_items"][2]["id"] = "X-1"

    def no_criteria(d):
        d["work_items"][2]["acceptance_criteria"] = []

    def duplicate_id(d):
        d["work_items"][2]["id"] = "WI-001"

    cases = {
        "unknown dependency": unknown_dependency,
        "cycle": cycle,
        "context not an object": context_not_an_object,
        "glossary entry without definition": glossary_entry_without_definition,
        "missing threshold": missing_threshold,
        "unknown epic": unknown_epic,
        "bad id": bad_id,
        "no criteria": no_criteria,
        "duplicate id": duplicate_id,
    }
    for name, mutate in cases.items():
        db = memory_db()
        doc = sample_work_items()
        mutate(doc)
        assert raises_value_error(import_work_items, db, doc) is not None, name + " was accepted"
        assert count(db, "SELECT COUNT(*) FROM tickets") == 0, name + " stored rows"
    assert raises_value_error(parse_work_items_json, "{not json") is not None, "invalid json was accepted"


def test_an_old_database_gets_the_work_item_columns_on_open():
    """The SQLite schema code migrate-from-sqlite runs on its copy brings an old PHP file up to date."""
    from ticket_runner import sqlite_legacy

    db = sqlite_legacy.connect(":memory:")
    db.execute("CREATE TABLE tickets (id INTEGER PRIMARY KEY, ticket_key TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT '', "
               "description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo', help_note TEXT NOT NULL DEFAULT '', "
               "pr_urls TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    db.execute("INSERT INTO tickets (ticket_key, summary, created_at, updated_at) "
               "VALUES ('T-1', 'Old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')")
    sqlite_legacy.migrate(db)
    sqlite_legacy.migrate(db)
    cols = [r["name"] for r in db.execute("PRAGMA table_info(tickets)").fetchall()]
    for col in ("work_item_id", "epic", "phase", "priority", "estimate_days", "depends_on", "sort_order", "queue_order", "spec",
                "pr_comments", "claim_boost", "review_epoch"):
        assert col in cols, "missing column " + col
    assert db.execute("SELECT summary FROM tickets WHERE ticket_key = 'T-1'").fetchone()["summary"] == "Old", "old row lost"


def test_acceptance_criteria_section_and_project_skill_change_are_checked():
    # The pull_request_problems checks belong to prverify.py.
    good = "## Testing\n\n`php tests/run.php`\n\n## Acceptance criteria\n\n- AC-1: unit test. Met.\n- AC-2: eval. Met.\n"
    assert acceptance_body_problems(["AC-1", "AC-2"], [good]) == [], "good body rejected"
    assert acceptance_body_problems([], ["nothing"]) == [], "plain ticket needs no section"
    assert acceptance_body_problems(["AC-1"], ["## Testing\n\nAC-1 done"]) != [], "missing heading accepted"
    missing = acceptance_body_problems(["AC-1", "AC-2"], ["## Acceptance criteria\n\n- AC-1 ok\n- AC-12 ok\n"])
    assert missing != [] and "AC-2" in missing[0], "AC-12 counted as AC-2, or AC-2 not reported"
    skill = ".cursor/skills/internal-audit-agent/SKILL.md"
    assert project_skill_problems(["src/a.py", skill], skill) == [], "skill change rejected"
    assert project_skill_problems(["src/a.py"], skill) != [], "missing skill change accepted"
    assert project_skill_problems(None, skill) != [], "unknown diff accepted"
    assert project_skill_problems(["src/a.py"], "") == [], "check not turned off"


def test_branch_changed_files_reads_a_real_git_branch(tmp_path):
    repo = tmp_path / "git"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                       capture_output=True, text=True, check=False)

    git("init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    git("add", "README.md")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "WI-001")
    (repo / ".cursor/skills/internal-audit-agent").mkdir(parents=True)
    (repo / ".cursor/skills/internal-audit-agent/SKILL.md").write_text("skill\n")
    (repo / "app.py").write_text("print(1)\n")
    git("add", "-A")
    git("commit", "-q", "-m", "work")
    changed = branch_changed_files(str(repo), "main")
    assert isinstance(changed, list) and ".cursor/skills/internal-audit-agent/SKILL.md" in changed and "app.py" in changed, \
        "changed files " + json.dumps(changed)
    assert "README.md" not in changed, "base file listed as changed"
    assert branch_changed_files(str(repo), "main; rm -rf /") is None, "unsafe base accepted"


def test_bin_import_php_checks_and_imports_the_real_backlog_file(tmp_path, monkeypatch):
    file = app_root() + "/internal-audit-agent-work-items.json"
    assert os.path.isfile(file), "backlog file missing at " + file
    # boot() reads .env from the app root: point it at an empty folder so the checkout's .env is not loaded.
    file_root = tmp_path / "root"
    file_root.mkdir()
    monkeypatch.setenv("TICKET_RUNNER_ROOT", str(file_root))

    def run(*extra: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        code = import_cli(["import.php", "--file", file, *extra], out, err)
        return code, out.getvalue() + err.getvalue()

    code, out = run("--check")
    assert code == 0 and "Nothing imported" in out, "check failed: " + out
    db = open_database()  # DATABASE_URL, the test's database
    assert count(db, "SELECT COUNT(*) FROM tickets") == 0, "check stored rows"
    code, out = run()
    doc = json.loads(Path(file).read_text(encoding="utf-8"))
    n = len(doc["work_items"])
    assert code == 0 and f"{n} created" in out, "import failed: " + out
    assert count(db, "SELECT COUNT(*) FROM tickets WHERE work_item_id != ''") == n, "not every item stored"
    assert count(db, "SELECT COUNT(*) FROM epics") == len(doc["epics"]), "epics not stored"
    db.close()
    code, out = run()
    assert code == 0 and f"{n} unchanged" in out, "re-import was not idempotent: " + out


def test_import_leaves_an_in_review_work_item_alone():
    db = memory_db()
    import_work_items(db, sample_work_items())
    db.execute("UPDATE tickets SET status = 'in_review', pr_comments = '[{\"id\":\"c\"}]' WHERE ticket_key = 'WI-001'")
    again = import_work_items(db, sample_work_items())
    assert again["skipped"].get("WI-001", "") == "in_review", "in review item was not left alone"
    assert row(db, "WI-001")["pr_comments"] == '[{"id":"c"}]', "import cleared saved comments"


def test_requirements_ids_are_checked_against_the_catalogue_and_the_item():
    assert work_items_problems(sample_with_requirements()) == [], "valid document rejected: " + " ".join(work_items_problems(sample_with_requirements()))
    doc = sample_with_requirements()
    doc["work_items"][0]["requirements"].append("FR-XXX-99")
    assert "FR-XXX-99, which is not in the requirements list" in " ".join(work_items_problems(doc)), "unknown requirement accepted"
    doc = sample_with_requirements()
    doc["work_items"][1]["acceptance_criteria"][0]["covers"] = ["NFR-SEC-01"]
    assert "covers NFR-SEC-01, which is not one of the item's requirements" in " ".join(work_items_problems(doc)), "cover outside the item accepted"
    doc = sample_with_requirements()
    doc["requirements"]["bad id"] = {"text": "x"}
    assert work_items_problems(doc) != [], "bad catalogue id accepted"
    assert work_items_problems(sample_work_items()) == [], "a document without requirements must still import"


def test_requirements_the_agent_sees_them_the_criteria_name_them_and_the_pull_request_must_cover_them():
    # The last check (pull_request_problems) belongs to prverify.py.
    db = memory_db()
    import_work_items(db, sample_with_requirements())
    ticket = row(db, "WI-001")
    block = work_item_prompt_block(ticket_spec(ticket), None, work_item_meta(db))
    assert "- FR-REG-04: One shared behaviour per legacy difference." in block, "requirement text missing from prompt"
    assert "- NFR-SEC-01: Passwords are hashed with argon2id." in block, "second requirement missing"
    assert "- AC-1 (proves FR-REG-04): " in block, "criterion link missing"
    assert "`## Requirements`" in block, "PR section rule missing"
    assert ticket_requirement_ids(ticket) == ["FR-REG-04", "NFR-SEC-01"], "ticket requirement ids"
    ok = "## Requirements\n- FR-REG-04: done via settings, AC-1\n- NFR-SEC-01: argon2id, AC-2\n\n## Testing\nphp t"
    assert requirement_body_problems(["FR-REG-04", "NFR-SEC-01"], [ok]) == [], "complete section rejected"
    outside = "## Requirements\n- FR-REG-04\n\n## Testing\nNFR-SEC-01 mentioned elsewhere"
    assert "Missing: NFR-SEC-01" in " ".join(requirement_body_problems(["FR-REG-04", "NFR-SEC-01"], [outside])), "id outside the section counted"
    assert requirement_body_problems(["FR-REG-04"], ["no section"]) != [], "missing section accepted"
    assert requirement_body_problems([], ["anything"]) == [], "ticket without requirements must pass"


def test_requirements_coverage_rolls_tickets_up_per_requirement():
    db = memory_db()
    import_work_items(db, sample_with_requirements())

    def coverage():
        tickets = db.execute("SELECT ticket_key, status, spec FROM tickets").fetchall()
        return requirement_coverage(coerce.json_decode(work_item_meta(db)["requirements"]), tickets)

    cov = coverage()
    assert cov["TR-01"]["state"] == "none" and cov["TR-01"]["tickets"] == [], "uncovered requirement wrong"
    assert cov["FR-REG-04"]["state"] == "todo" and len(cov["FR-REG-04"]["tickets"]) == 2, "todo rollup wrong"
    assert cov["NFR-SEC-01"]["tickets"][0]["criteria"] == [], "unproved requirement should have no criteria"
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'")
    cov = coverage()
    assert cov["NFR-SEC-01"]["state"] == "done", "single done ticket should finish the requirement"
    assert cov["FR-REG-04"]["state"] == "in_progress", "half done should be in progress: " + cov["FR-REG-04"]["state"]
    db.execute("UPDATE tickets SET status = 'in_review' WHERE ticket_key = 'WI-002'")
    cov = coverage()
    assert cov["FR-REG-04"]["state"] == "in_progress", "done plus review is still in progress"
