"""Shared helpers for the tickets / work items / projects / requirements tests (tests/run.php helpers)."""

from __future__ import annotations

import copy
import sqlite3

import pytest

from ticket_runner.db import fetch_one


@pytest.fixture(autouse=True)
def project_storage(tmp_path, monkeypatch):
    """Project documents go to a temp folder, never to data/projects of the checkout."""
    path = tmp_path / "project-storage"
    monkeypatch.setenv("PROJECT_STORAGE", str(path))
    return path


def row(db: sqlite3.Connection, key: str) -> dict:
    found = fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :key", {"key": key})
    if found is None:
        raise RuntimeError(f"missing row {key}")
    return found


def count(db: sqlite3.Connection, sql: str) -> int:
    return int(next(iter(db.execute(sql).fetchone().values())))


def sample_evidence(command: str = "php tests/run.php") -> str:
    return f"Command: {command}\nResult: exit 0\nCaptured: 2026-01-01T00:00:00+00:00\nOutput:\nok\n"


def _ac(id: str) -> dict:
    return {"id": id, "criterion": "Given x, when y, then z.", "verification": "unit: tests/x.py", "threshold": "100%"}


def sample_work_items() -> dict:
    return {
        "project": "Demo",
        "version": "1.0",
        "conventions": {"reference_hardware": {"REF-CPU": "8 vCPU"}},
        "global_definition_of_done": ["CI is green."],
        "glossary": [
            {"term": "Masking / masked", "definition": "Replacing sensitive values with tokens."},
            {"term": "Unused", "definition": "Not used."},
        ],
        "epics": [
            {"id": "E01", "name": "Foundations", "description": "Base."},
            {"id": "E02", "name": "Privacy", "description": ""},
        ],
        "work_items": [
            {"id": "WI-001", "title": "Scaffold", "epic": "E01", "phase": 0, "priority": "must", "estimate_days": 2,
             "depends_on": [], "description": "Repo.", "scope": {"in": ["CI"], "out": ["Deploy"]},
             "deliverables": ["README"], "acceptance_criteria": [_ac("AC-1"), _ac("AC-2")],
             "metrics": [{"name": "CI", "target": "<= 10 min", "how_measured": "timer"}],
             "definition_of_done": ["README checked"]},
            {"id": "WI-002", "title": "Detectors", "epic": "E02", "phase": 0, "priority": "must", "estimate_days": 3,
             "depends_on": ["WI-001"], "description": "L1.",
             "context": {"short_name": "L1 detectors", "why": "First masking layer.", "provides": "Typed spans.",
                         "builds_on": [{"id": "WI-001", "title": "Scaffold", "provides": "A repo and CI."}],
                         "needed_by": [{"id": "WI-009", "title": "Later thing"}], "terms": ["Masking / masked"]},
             "acceptance_criteria": [_ac("AC-1")], "definition_of_done": []},
            {"id": "WI-003", "title": "Vault", "epic": "E02", "phase": 0, "priority": "must", "estimate_days": 1.5,
             "depends_on": [], "description": "Tokens.", "acceptance_criteria": [_ac("AC-1")], "definition_of_done": []},
        ],
    }


def sample_with_requirements() -> dict:
    doc = sample_work_items()
    doc["requirements"] = {
        "FR-REG-04": {"text": "One shared behaviour per legacy difference.", "kind": "functional", "priority": "must"},
        "NFR-SEC-01": {"text": "Passwords are hashed with argon2id.", "kind": "non-functional"},
        "TR-01": {"text": "Every legacy action has a decision.", "kind": "transition"},
    }
    doc["work_items"][0]["requirements"] = ["FR-REG-04", "NFR-SEC-01"]
    doc["work_items"][0]["acceptance_criteria"][0]["covers"] = ["FR-REG-04"]
    doc["work_items"][1]["requirements"] = ["FR-REG-04"]
    doc["work_items"][1]["acceptance_criteria"][0]["covers"] = ["FR-REG-04"]
    return copy.deepcopy(doc)


def raises_value_error(fn, *args, **kwargs) -> str | None:
    """The ValueError message, or None when nothing was raised (the PHP tests' $threw pattern)."""
    try:
        fn(*args, **kwargs)
    except ValueError as e:
        return str(e)
    return None
