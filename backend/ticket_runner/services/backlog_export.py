"""Export a project's requirements, or its whole backlog, as a work items document that another ticket-runner
imports (see docs/spec.md "Export and import (added)").

- export_requirements: the requirement catalogue alone, as a requirements-only document.
- export_backlog: the full document: the backlog metadata, the epics, the catalogue, and one work item per
  ticket that has a work-item spec, with the ticket's current fields.

Ticket statuses are not exported: an imported backlog starts as to do. `exported_from` and `excluded` are
top-level metadata that import ignores.

A ticket whose key is not a work item id (a board ticket such as T-12, or one an agent draft added such as
S-4) is left out and listed in `excluded`, with the dependencies that pointed at it. It is not renamed to a
fresh WI-NNN: a renamed copy would be a second ticket for the same work as soon as the export is imported back
into an instance that still has the original (the same project, or a copy of it), and the new id would mean
nothing to the people who know the ticket by its key. Exporting only what keeps its identity means a re-import
is always idempotent.
"""

from __future__ import annotations

import copy
import math
import re
import sqlite3
from typing import Any

from .. import php
from ..config import now_iso
from ..db import fetch_all
from ..php import EMPTY_OBJECT, get, is_array, is_empty, is_list, to_str, trim, values
from .projects import project_by_id
from .reqcatalog import requirement_catalogue
from .workitems import list_epics, ticket_dependencies, ticket_spec, work_item_id_ok, work_item_meta, work_items_problems

def project_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", php.lower(to_str(name))).strip("-")
    return slug[:60].strip("-") or "project"


def export_filename(project: dict, what: str, when: str = "") -> str:
    """<project-slug>-requirements-YYYYMMDD.json or <project-slug>-backlog-YYYYMMDD.json."""
    day = re.sub(r"[^0-9]", "", (when or now_iso())[:10])
    return project_slug(to_str(get(project, "name", ""))) + "-" + what + "-" + day + ".json"


def _project(db: sqlite3.Connection, project_id: int) -> dict:
    project = project_by_id(db, project_id) if project_id > 0 else None
    if project_id > 0 and project is None:
        raise ValueError("That project does not exist.")
    return project or {"id": 0, "name": ""}


def _exported_from(project: dict) -> dict:
    from .users import public_url

    return {"instance": public_url(), "project": to_str(get(project, "name", "")), "exported_at": now_iso()}


def _catalogue(db: sqlite3.Connection, project_id: int) -> dict:
    out: dict[str, dict] = {}
    for rid, req in requirement_catalogue(db, project_id).items():
        out[rid] = {
            "text": to_str(req.get("text", "")),
            "kind": to_str(req.get("kind", "")),
            "priority": to_str(req.get("priority", "")),
            "source": to_str(req.get("source", "")),
            "origin": "board" if req.get("origin", "") == "board" else "file",
        }
    return out


def _decoded(meta: dict, key: str, want_list: bool) -> Any:
    value = php.json_decode(meta.get(key, ""))
    if want_list:
        return values(value) if is_array(value) and is_list(value) else []
    if not is_array(value) or (is_list(value) and not is_empty(value)):
        return {}
    return value if isinstance(value, dict) else {}


def export_requirements(db: sqlite3.Connection, project_id: int) -> dict:
    """A requirements-only document: every catalogue entry, and no work items."""
    project = _project(db, project_id)
    meta = work_item_meta(db, project_id)
    return {
        "project": meta.get("project", "") or to_str(get(project, "name", "")),
        "version": meta.get("version", ""),
        "exported_from": _exported_from(project),
        "requirements": _catalogue(db, project_id) or EMPTY_OBJECT,
        "work_items": [],
    }


def _number(value: Any) -> int | float:
    number = php.to_float(value)
    return int(number) if math.floor(number) == number else number


def _work_item(row: dict, spec: dict) -> dict:
    """The stored spec with the ticket's current fields over it."""
    item: dict[str, Any] = copy.deepcopy(spec)
    item["id"] = to_str(row["ticket_key"])
    item["title"] = trim(to_str(row.get("summary") or ""))
    description = trim(to_str(row.get("description") or ""))
    if description != "" or "description" in item:
        item["description"] = description
    for field, column in (("epic", "epic"), ("priority", "priority")):
        value = to_str(row.get(column) or "")
        if value != "":
            item[field] = value
        else:
            item.pop(field, None)
    if row.get("phase") is not None:
        item["phase"] = php.to_int(row["phase"])
    else:
        item.pop("phase", None)
    if row.get("estimate_days") is not None:
        item["estimate_days"] = _number(row["estimate_days"])
    else:
        item.pop("estimate_days", None)
    item["depends_on"] = ticket_dependencies(row)
    return item


def _drop_dependencies(items: list[dict], gone: set[str], excluded: list[dict]) -> None:
    """Remove dependencies on tickets that are not exported, and note them on the excluded entry."""
    by_key = {e["key"]: e for e in excluded}
    for item in items:
        kept = []
        for dep in item.get("depends_on", []):
            if dep in gone:
                if dep in by_key:
                    by_key[dep].setdefault("needed_by", []).append(item["id"])
            else:
                kept.append(dep)
        item["depends_on"] = kept


def export_backlog(db: sqlite3.Connection, project_id: int) -> dict:
    """The full work items document of the project. Raises ValueError only when the result would not import,
    which the exclusions below are there to prevent."""
    project = _project(db, project_id)
    meta = work_item_meta(db, project_id)
    catalogue = _catalogue(db, project_id)
    epics = [{"id": to_str(e["epic_id"]), "name": to_str(e["name"]), "description": to_str(e["description"])}
             for e in list_epics(db, project_id).values()]
    rows = fetch_all(
        db,
        "SELECT * FROM tickets WHERE project_id = :project ORDER BY sort_order IS NULL, sort_order ASC, ticket_key ASC",
        {"project": project_id},
    )
    items: list[dict] = []
    excluded: list[dict] = []
    for row in rows:
        key = to_str(row["ticket_key"])
        spec = ticket_spec(row)
        reason = ""
        if not work_item_id_ok(key):
            reason = "its key is not a work item id (WI-NNN)"
        elif spec is None:
            reason = "it has no work item spec"
        elif not is_array(get(spec, "acceptance_criteria")) or is_empty(spec["acceptance_criteria"]):
            reason = "it has no acceptance criteria"
        if reason != "":
            excluded.append({"key": key, "title": to_str(row.get("summary") or ""), "reason": reason})
            continue
        items.append(_work_item(row, spec))

    # Dependencies on tickets that are not exported (left out above, or not in this project) are dropped.
    _drop_dependencies(items, {e["key"] for e in excluded} | _unknown_dependencies(items), excluded)

    doc: dict[str, Any] = {
        "project": meta.get("project", "") or to_str(get(project, "name", "")),
        "version": meta.get("version", ""),
        "exported_from": _exported_from(project),
    }
    overview = _decoded(meta, "overview", False)
    if overview:
        doc["overview"] = overview
    conventions = _decoded(meta, "conventions", False)
    if conventions:
        doc["conventions"] = conventions
    doc["global_definition_of_done"] = _decoded(meta, "global_definition_of_done", True)
    doc["glossary"] = [g for g in _decoded(meta, "glossary", True)
                       if is_array(g) and trim(to_str(get(g, "term", ""))) != "" and trim(to_str(get(g, "definition", ""))) != ""]
    stack = _decoded(meta, "tech_stack", False)
    if stack and is_array(get(stack, "choices")):
        doc["tech_stack"] = stack
    doc["epics"] = epics
    doc["requirements"] = catalogue or EMPTY_OBJECT
    doc["work_items"] = items

    # Anything still wrong (an epic or a requirement that is gone) leaves that item out rather than failing.
    for _ in range(len(items) + 1):
        problems = work_items_problems(_plain(doc))
        if not problems:
            break
        bad = {p.split(" ", 1)[0] for p in problems if work_item_id_ok(p.split(" ", 1)[0])}
        bad &= {i["id"] for i in doc["work_items"]}
        if not bad:
            raise ValueError("The export would not import: " + " ".join(problems[:5]))
        for item in doc["work_items"]:
            if item["id"] in bad:
                excluded.append({"key": item["id"], "title": item["title"],
                                 "reason": "it does not pass the import checks: "
                                 + " ".join(p for p in problems if p.startswith(item["id"] + " "))})
        doc["work_items"] = [i for i in doc["work_items"] if i["id"] not in bad]
        _drop_dependencies(doc["work_items"], bad, excluded)
    doc["excluded"] = excluded
    return doc


def _unknown_dependencies(items: list[dict]) -> set[str]:
    ids = {i["id"] for i in items}
    return {d for i in items for d in i.get("depends_on", []) if d not in ids}


def _plain(doc: dict) -> dict:
    """The document as import reads it (the empty-object marker as {})."""
    return php.json_decode(php.json_encode(doc))
