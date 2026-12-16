"""tests/run.php tests whose subject is src/map.php (the data part; the page HTML belongs to the API)."""

from __future__ import annotations

import json

from _core_fixtures import project_storage, raises_value_error, sample_work_items  # noqa: F401

from ticket_runner.db import memory_db
from ticket_runner.services.map import critical_path, days_label, map_view_data
from ticket_runner.services.tickets import create_todo_ticket
from ticket_runner.services.workitems import import_work_items


def test_critical_path_follows_the_longest_chain_by_estimate():
    items = {
        "A": {"d": 2.0, "dep": []},
        "B": {"d": 5.0, "dep": ["A"]},
        "C": {"d": 1.0, "dep": ["A"]},
        "D": {"d": 1.5, "dep": ["B", "C"]},
        "E": {"d": 3.0, "dep": []},
    }
    cp = critical_path(items)
    assert cp["path"] == ["A", "B", "D"] and abs(cp["days"] - 8.5) < 0.001, "critical path " + json.dumps(cp)
    assert critical_path({})["path"] == [], "empty backlog"
    assert days_label(4.0) == "4" and days_label(1.5) == "1.5", "day labels"


def test_map_data_carries_overview_live_statuses_reverse_dependencies_and_glossary():
    db = memory_db()
    doc = sample_work_items()
    doc["overview"] = {"summary": "What it is.", "phases": [{"phase": 0, "title": "Start", "text": "First."}]}
    import_work_items(db, doc)
    create_todo_ticket(db, "Manual ticket", "")
    db.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'")
    data = map_view_data(db)
    assert len(data["items"]) == 3, "manual ticket leaked into the map or items missing"
    by_id = {item["id"]: item for item in data["items"]}
    assert by_id["WI-001"]["st"] == "done" and by_id["WI-002"]["st"] == "todo", "statuses"
    assert by_id["WI-001"]["nb"] == ["WI-002"] and by_id["WI-002"]["dep"] == ["WI-001"], "reverse dependencies"
    assert by_id["WI-002"]["why"] == "First masking layer." and by_id["WI-002"]["s"] == "L1 detectors", "context"
    assert data["overview"]["summary"] == "What it is.", "overview"
    assert len(data["glossary"]) == 2 and data["epics"]["E02"] == "Privacy", "glossary and epics"
    assert data["critical"] == ["WI-001", "WI-002"] and abs(data["critical_days"] - 5.0) < 0.001, "critical path " + json.dumps(data["critical"])
    bad = sample_work_items()
    bad["overview"] = ["a", "b"]
    assert raises_value_error(import_work_items, memory_db(), bad) is not None, "a list overview was accepted"


def test_map_page_requires_the_login_and_renders_the_backlog_when_signed_in():
    """Data part only: what the page renders comes from map_view_data. Login and HTML are the API's tests."""
    db = memory_db()
    doc = sample_work_items()
    doc["overview"] = {"summary": "Summary <b>escaped</b>.", "session_flow": [{"title": "Step one", "text": "Do it.", "refs": ["WI-001"]}]}
    import_work_items(db, doc)
    db.execute("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'WI-001'")
    data = map_view_data(db)
    assert data["project"] == "Demo", "map data is missing the project name"
    assert data["overview"]["summary"] == "Summary <b>escaped</b>.", "overview summary not kept raw (the page escapes it)"
    assert data["overview"]["session_flow"][0]["title"] == "Step one", "map data is missing the session flow"
    assert any(item["id"] == "WI-001" and item["st"] == "in_progress" for item in data["items"]), "map data is missing WI-001"
    assert any(g.get("term") == "Masking / masked" for g in data["glossary"]), "map data is missing the glossary"
    assert data["critical"] != [], "map data has no critical path"
