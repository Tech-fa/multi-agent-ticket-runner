"""Epics on the board: stored in epics, created in the UI or from a work items import."""

from __future__ import annotations

import re
from typing import Any

from ..db import Connection, fetch_one, lock_project, transaction
from ..coerce import get, to_str, trim
from .evidence import text_length
from .workitems import epic_id_ok, list_epics


def next_epic_id(db: Connection, project_id: int) -> str:
    """The next free E01-style id when the form leaves id blank."""
    highest = 0
    for eid in list_epics(db, project_id):
        m = re.fullmatch(r"E([0-9]+)", to_str(eid), re.I)
        if m:
            highest = max(highest, int(m.group(1)))
    return "E" + str(highest + 1).zfill(2)


def clean_epic_fields(input: dict) -> dict[str, str]:
    name = trim(to_str(get(input, "name", "")))
    if name == "" or text_length(name) > 250:
        raise ValueError("An epic needs a name of 1 to 250 characters.")
    description = trim(to_str(get(input, "description", "")).replace("\r\n", "\n"))
    if text_length(description) > 8000:
        raise ValueError("The epic description must be 8000 characters or fewer.")
    return {"name": name, "description": description}


def add_epic(db: Connection, project_id: int, input: dict) -> str:
    """Add an epic on the board. An empty id gets the next free E01-style id."""
    from .projects import project_by_id

    if project_id > 0 and project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    fields = clean_epic_fields(input)
    epic_id = trim(to_str(get(input, "id", "")))
    with transaction(db):
        lock_project(db, project_id)
        if epic_id == "":
            epic_id = next_epic_id(db, project_id)
        if not epic_id_ok(epic_id):
            raise ValueError("Epic id must start with a letter and use only letters, digits, _ or -.")
        if epic_id in list_epics(db, project_id):
            raise ValueError(epic_id + " is already an epic.")
        sort = fetch_one(
            db,
            "SELECT COALESCE(MAX(sort_order), -1) + 1 AS n FROM epics WHERE project_id = :project",
            {"project": project_id},
        )
        n = int(sort["n"]) if sort is not None else 0
        db.execute(
            """INSERT INTO epics (project_id, epic_id, name, description, sort_order)
               VALUES (:project, :id, :name, :description, :sort)""",
            {"project": project_id, "id": epic_id, "name": fields["name"], "description": fields["description"], "sort": n},
        )
    return epic_id