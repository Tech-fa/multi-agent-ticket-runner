"""tests/run.php tests whose subject is src/projects.php.

The PHP tests also build the agent prompt with agent_command (agent.php); those checks are here too.
"""

from __future__ import annotations

import os
from pathlib import Path

from _core_fixtures import project_storage, raises_value_error, sample_work_items  # noqa: F401

from ticket_runner.db import memory_db
from ticket_runner.services.agent import agent_command
from ticket_runner.services.projects import (
    agent_config_for_project,
    create_project,
    list_project_documents,
    materialize_project_documents,
    project_by_id,
    project_style,
    project_style_path,
    save_project_document,
    save_project_style,
    update_project,
)
from ticket_runner.services.tickets import create_todo_ticket, list_tickets
from ticket_runner.services.workitems import import_work_items, list_epics


def test_a_project_has_its_own_board_skills_and_knowledge_hub(tmp_path):
    db = memory_db()
    (tmp_path / "project").mkdir()
    directory = os.path.realpath(tmp_path / "project")
    project = create_project(db, "Audit", directory, "main", ".cursor/skills/audit/SKILL.md", "A")
    id = int(project["id"])
    assert project["directory"] == directory and project["key_prefix"] == "A", "project fields"
    roles = [d["role"] for d in list_project_documents(db, id)]
    assert roles == [], "new projects get no default documents"
    save_project_document(db, id, 0, "knowledge", "Architecture", "The sandbox is the trust boundary.\n")
    save_project_document(db, id, 0, "skill", "Ticket skill", "Branch name is the ticket key.\n")
    arch = ""
    for file in materialize_project_documents(db, id):
        if file["title"] == "Architecture":
            arch = file["path"]
    assert arch != "" and os.path.isfile(arch) and "trust boundary" in Path(arch).read_text(), "knowledge file was not written"
    create_todo_ticket(db, "On the project", "", "A", id)
    create_todo_ticket(db, "Outside", "")
    keys = [str(r["ticket_key"]) for r in list_tickets(db, id)]
    assert keys == ["A-1"], "board was not limited to the project: " + ",".join(keys)
    config = agent_config_for_project(db, project_by_id(db, id))
    titles = [d["title"] for d in config["documents"]]
    assert "Architecture" in titles and config["repo_path"] == directory, "agent config is missing the project"
    assert config["project_skill"] == ".cursor/skills/audit/SKILL.md", "checkout skill missing"
    text = "\n".join(agent_command(config, {"ticket_key": "A-1", "summary": "On the project", "description": "", "help_note": ""}))
    assert "Knowledge hub" in text and "Architecture" in text and directory in text, "agent prompt is missing the project"
    assert ".cursor/skills/audit/SKILL.md" in text, "checkout skill missing from the prompt"
    second = create_project(db, "Other", directory, "develop", "", "B")
    import_work_items(db, sample_work_items(), int(second["id"]))
    assert list_epics(db, int(second["id"]))["E01"]["name"] == "Foundations", "import did not stay on the project"
    assert list_epics(db, id) == {}, "import leaked epics onto the other project"


def test_cypress_a_project_stores_an_outside_cypress_directory_and_an_edit_without_it_keeps_it(tmp_path):
    db = memory_db()
    base = tmp_path / "cy"
    (base / "app/inner").mkdir(parents=True)
    (base / "app-cypress").mkdir(parents=True)
    app = os.path.realpath(base / "app")
    cy = os.path.realpath(base / "app-cypress")
    project = create_project(db, "App", app, "main", "", "C", False, cy + "/")
    assert project["cypress_directory"] == cy, "cypress directory not stored: " + project["cypress_directory"]
    pid = int(project["id"])
    update_project(db, pid, "App", app, "main", "", "C")
    assert project_by_id(db, pid)["cypress_directory"] == cy, "edit without the field cleared it"
    update_project(db, pid, "App", app, "main", "", "C", "")
    assert project_by_id(db, pid)["cypress_directory"] == "", "empty field did not turn Cypress off"
    for bad in (str(base / "missing"), app + "/inner", app):
        assert raises_value_error(update_project, db, pid, "App", app, "main", "", "C", bad) is not None, "accepted " + bad
    update_project(db, pid, "App", app, "main", "", "C", cy)
    config = agent_config_for_project(db, project_by_id(db, pid))
    assert config["cypress_path"] == cy, "cypress dir not in the agent config"
    ticket = {"ticket_key": "C-1", "summary": "Filter", "description": "", "help_note": ""}
    argv = agent_command(config, ticket)
    text = "\n".join(argv)
    i = argv.index(cy) if cy in argv else -1
    assert i > 0 and argv[i - 1] == "--add-dir" and i < argv.index("-p"), "cypress dir not added before the prompt"
    assert "Before you change application code, write Cypress specs from the ticket" in text, "requirements-first rule missing"
    assert "They must fail for the new behaviour" in text, "must-fail-first rule missing"
    assert "--cypress-cmd" in text and "--cypress-skip" in text, "cypress report lines missing"
    update_project(db, pid, "App", app, "main", "", "C", "")
    off = "\n".join(agent_command(agent_config_for_project(db, project_by_id(db, pid)), ticket))
    assert "Cypress" not in off and "--cypress" not in off, "cypress text present while off"


def test_style_page_optional_stored_per_project_written_out_and_named_in_the_prompt(tmp_path):
    db = memory_db()
    (tmp_path / "style").mkdir()
    directory = os.path.realpath(tmp_path / "style")
    id = int(create_project(db, "Shop", directory, "main", "", "S")["id"])
    ticket = {"ticket_key": "S-1", "summary": "A screen", "description": "", "help_note": ""}
    config = agent_config_for_project(db, project_by_id(db, id))
    assert config["style_path"] == "", "a project without a style page got one"
    assert "Style page:" not in "\n".join(agent_command(config, ticket)), "prompt names a missing style page"
    save_project_style(db, id, "<!DOCTYPE html><p>Buttons are green.</p>\r\n")
    config = agent_config_for_project(db, project_by_id(db, id))
    assert config["style_path"] == project_style_path(id) and "Buttons are green." in Path(config["style_path"]).read_text(), \
        "style page not written"
    text = "\n".join(agent_command(config, ticket))
    assert "Style page: " + project_style_path(id) in text and "need_help" in text and "are shared" in text, \
        "prompt is missing the style page"
    assert project_style(db, id) == "<!DOCTYPE html><p>Buttons are green.</p>\n", "CRLF was not normalised"
    save_project_style(db, id, "  \n")
    assert project_style(db, id) == "" and not os.path.isfile(project_style_path(id)), "empty save did not remove the style page"
