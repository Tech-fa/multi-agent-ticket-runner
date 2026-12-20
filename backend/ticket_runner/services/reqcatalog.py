"""The requirement catalogue of a project (src/reqcatalog.php).

Kept in work_item_meta under "requirements" as {id: {text, kind, priority, source, origin?}}. A work items
import writes the file's requirements; requirements added on the board carry origin "board" and survive a
re-import (see import_work_items).
"""

from __future__ import annotations

import re
from typing import Any

from .. import coerce
from ..db import Connection, fetch_all, lock_project, transaction
from ..coerce import EMPTY_OBJECT, get, is_array, to_str, trim
from .evidence import text_length
from .workitems import item_requirement_ids, requirement_id_ok, ticket_spec, work_item_meta


def requirement_kinds() -> dict[str, str]:
    """kind => label, in the order the form offers them."""
    return {
        "functional": "Functional",
        "non-functional": "Non-functional",
        "business": "Business",
        "constraint": "Constraint",
        "interface": "Interface",
        "data": "Data",
        "transition": "Transition",
    }


def requirement_kind_prefix(kind: str) -> str:
    """The id prefix a new requirement of this kind gets when no id is typed."""
    return {
        "functional": "FR",
        "non-functional": "NFR",
        "business": "BR",
        "constraint": "CON",
        "interface": "IFR",
        "data": "DR",
        "transition": "TR",
    }.get(kind, "REQ")


def requirement_priorities() -> dict[str, str]:
    return {"must": "Must", "should": "Should", "could": "Could"}


def requirement_catalogue(db: Connection, project_id: int) -> dict[str, dict[str, str]]:
    decoded = coerce.json_decode(work_item_meta(db, project_id).get("requirements", "{}"))
    if not is_array(decoded):
        return {}
    out: dict[str, dict[str, str]] = {}
    for id, req in coerce.items(decoded):
        if is_array(req):
            out[to_str(id)] = {to_str(k): (to_str(v) if isinstance(v, (str, int, float, bool)) else "") for k, v in coerce.items(req)}
    return out


def store_requirement_catalogue(db: Connection, project_id: int, catalogue: dict) -> None:
    db.execute(
        """INSERT INTO work_item_meta (project_id, meta_key, value) VALUES (:project, 'requirements', :v)
         ON CONFLICT(project_id, meta_key) DO UPDATE SET value = excluded.value""",
        {
            "project": project_id,
            "v": coerce.json_encode(catalogue if catalogue else EMPTY_OBJECT, unescaped_slashes=True, unescaped_unicode=True),
        },
    )


def next_requirement_id(catalogue: dict, prefix: str, area: str = "") -> str:
    """The next free id for a prefix and optional area: FR-RSK-03 after FR-RSK-02, or FR-03 with no area."""
    stem = prefix if area == "" else prefix + "-" + area
    highest = 0
    for id in catalogue.keys():
        m = re.fullmatch(re.escape(stem) + r"-([0-9]+)", to_str(id))
        if m:
            highest = max(highest, int(m.group(1)))
    return stem + "-" + str(highest + 1).rjust(2, "0")


def clean_requirement_fields(input: dict, current_kind: str = "") -> dict[str, str]:
    """Check the editable fields of a requirement: text, kind, priority, source."""
    text = trim(to_str(get(input, "text", "")).replace("\r\n", "\n"))
    if text == "" or text_length(text) > 2000:
        raise ValueError("A requirement needs a text of 1 to 2000 characters.")
    kind = trim(to_str(get(input, "kind", "")))
    if kind not in requirement_kinds() and kind != current_kind:
        raise ValueError("Choose a requirement type.")
    priority = trim(to_str(get(input, "priority", "")))
    if priority != "" and priority not in requirement_priorities():
        raise ValueError("Priority must be must, should or could.")
    source = trim(re.sub(r"\s+", " ", to_str(get(input, "source", "")), flags=re.A))
    if text_length(source) > 200:
        raise ValueError("The source must be 200 characters or fewer.")
    return {"text": text, "kind": kind, "priority": priority, "source": source}


def add_requirement(db: Connection, project_id: int, input: dict) -> str:
    """Add a requirement on the board. An empty id gets the next free one from the type and area."""
    from .projects import project_by_id

    if project_id > 0 and project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    fields = clean_requirement_fields(input)
    id = coerce.upper(trim(to_str(get(input, "id", ""))))
    area = coerce.upper(trim(to_str(get(input, "area", ""))))
    if area != "" and re.fullmatch(r"[A-Z0-9]{1,10}", area) is None:
        raise ValueError("The area is up to 10 letters or digits, like RSK.")
    with transaction(db):
        lock_project(db, project_id)  # the catalogue is read, changed and written back
        catalogue = requirement_catalogue(db, project_id)
        if id == "":
            id = next_requirement_id(catalogue, requirement_kind_prefix(fields["kind"]), area)
        if not requirement_id_ok(id):
            raise ValueError("Requirement " + id + " needs an id like FR-REG-04.")
        if id in catalogue:
            raise ValueError(id + " is already a requirement.")
        catalogue[id] = {**fields, "origin": "board"}
        store_requirement_catalogue(db, project_id, catalogue)
    return id


def update_requirement(db: Connection, project_id: int, id: str, input: dict) -> None:
    """Change a requirement's text, type, priority or source. The id never changes."""
    with transaction(db):
        lock_project(db, project_id)  # the catalogue is read, changed and written back
        catalogue = requirement_catalogue(db, project_id)
        if id not in catalogue:
            raise ValueError("That requirement does not exist.")
        fields = clean_requirement_fields(input, to_str(catalogue[id].get("kind", "")))
        if "origin" in catalogue[id]:
            fields["origin"] = catalogue[id]["origin"]
        catalogue[id] = fields
        store_requirement_catalogue(db, project_id, catalogue)


def requirement_ticket_keys(db: Connection, project_id: int, id: str) -> list[str]:
    """Keys of the project's tickets that list the requirement."""
    keys = []
    for row in fetch_all(db, "SELECT ticket_key, spec FROM tickets WHERE project_id = :project AND spec != ''", {"project": project_id}):
        spec = ticket_spec(row)
        if spec is not None and id in item_requirement_ids(spec):
            keys.append(to_str(row["ticket_key"]))
    return keys


def delete_requirement(db: Connection, project_id: int, id: str) -> None:
    """Delete a requirement that no ticket lists and no open draft is working on."""
    with transaction(db):
        lock_project(db, project_id)  # the catalogue is read, changed and written back
        catalogue = requirement_catalogue(db, project_id)
        if id not in catalogue:
            raise ValueError("That requirement does not exist.")
        keys = requirement_ticket_keys(db, project_id, id)
        if keys:
            raise ValueError(id + " is delivered by " + ", ".join(keys) + ". Remove it from those tickets first.")
        from .drafts import open_draft_requirement_ids  # drafts.py is ported separately

        if id in open_draft_requirement_ids(db, project_id):
            raise ValueError(id + " is in an open draft. Discard the draft first.")
        del catalogue[id]
        store_requirement_catalogue(db, project_id, catalogue)


def merge_imported_requirements(from_file: dict, existing: dict) -> dict:
    """The catalogue a work items import stores: the file's requirements, plus those added on the board
    that the file does not define. Requirements from an earlier import that the file dropped are gone."""
    merged: dict[str, Any] = dict(from_file)
    for id, req in existing.items():
        if get(req, "origin", "") == "board" and id not in merged:
            merged[id] = req
    return merged


def merge_requirements_only(from_file: dict, existing: dict) -> dict:
    """The catalogue a requirements-only import stores: everything already there, with the file's entries
    added or replacing those with the same id (the file wins for ids it defines). Nothing is dropped."""
    merged: dict[str, Any] = dict(existing)
    for id, req in from_file.items():
        merged[id] = req
    return merged
