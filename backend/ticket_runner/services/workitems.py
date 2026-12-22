"""Work items: tickets imported from a backlog JSON file (src/workitems.php, see docs/spec.md "Work items").

A work item ticket uses the work item id as its key (for example WI-007) and keeps the full item as JSON
in tickets.spec. Epics are stored for reference and display only. Dependencies gate the claim: a work
item runs only when every item it depends on is done. The schema is in ticket_runner/db.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any

from .. import coerce
from ..config import env_value, now_iso
from ..db import Connection, fetch_all, fetch_one, lock_project, transaction
from ..coerce import EMPTY_OBJECT, get, is_array, is_empty, is_list, isset, to_str, trim, values
from .evidence import text_length

_JSON_FLAGS = {"unescaped_slashes": True, "unescaped_unicode": True}


def _json(value: Any) -> str:
    return coerce.json_encode(value, **_JSON_FLAGS)


def work_item_id_ok(id: str) -> bool:
    return re.fullmatch(r"WI-[0-9]{3,}", id) is not None


def epic_id_ok(id: str) -> bool:
    return re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,19}", id) is not None


def string_list_ok(value: Any) -> bool:
    """True when the value is a list of non-empty strings."""
    if not is_array(value) or not is_list(value):
        return False
    for entry in values(value):
        if not isinstance(entry, str) or trim(entry) == "":
            return False
    return True


def requirement_id_ok(id: str) -> bool:
    """A requirement id such as FR-REG-04, NFR-SEC-01 or TR-01."""
    return re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:-[A-Z0-9]{1,10}){1,3}", id) is not None


def work_items_requirements(doc: dict) -> dict[str, dict[str, str]]:
    """The document's requirement catalogue: id => {text, kind, priority, source}. Empty when it has none."""
    out: dict[str, dict[str, str]] = {}
    catalogue = get(doc, "requirements", [])
    if not is_array(catalogue) or is_list(catalogue):
        return {}
    for id, req in catalogue.items():
        if not is_array(req):
            continue
        out[to_str(id)] = {
            "text": trim(to_str(get(req, "text", ""))),
            "kind": trim(to_str(get(req, "kind", ""))),
            "priority": trim(to_str(get(req, "priority", ""))),
            "source": trim(to_str(get(req, "source", ""))),
        }
    return out


def item_requirement_ids(spec: Any) -> list[str]:
    """The requirement ids a work item delivers."""
    reqs = get(spec, "requirements")
    return [id for id in (values(reqs) if is_array(reqs) else []) if isinstance(id, str) and id != ""]


def criterion_covers(ac: Any) -> list[str]:
    """The requirement ids an acceptance criterion proves."""
    covers = get(ac, "covers")
    return [id for id in (values(covers) if is_array(covers) else []) if isinstance(id, str) and id != ""]


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_float(value: Any) -> bool:
    return type(value) is float


def work_items_problems(doc: dict) -> list[str]:
    """Check a decoded work items document. Empty means it can be imported."""
    problems: list[str] = []
    catalogue: dict[str, bool] = {}
    if isset(doc, "requirements"):
        reqs = doc["requirements"]
        if not is_array(reqs) or (is_list(reqs) and not is_empty(reqs)):
            problems.append("requirements must be an object of requirement id to requirement.")
        else:
            for rid, req in coerce.items(reqs):
                rid = to_str(rid)
                if not requirement_id_ok(rid):
                    problems.append("Requirement " + rid + " needs an id like FR-REG-04.")
                elif not is_array(req) or not isinstance(get(req, "text"), str) or trim(req["text"]) == "":
                    problems.append("Requirement " + rid + " needs a text.")
                catalogue[rid] = True
    epic_ids: dict[str, bool] = {}
    epics = get(doc, "epics", [])
    if not is_array(epics) or not is_list(epics):
        problems.append("epics must be a list.")
        epics = []
    for n, epic in enumerate(values(epics)):
        id = to_str(get(epic, "id", "")) if is_array(epic) else ""
        if not epic_id_ok(id):
            problems.append("Epic #" + str(n + 1) + " needs an id of letters, digits, _ or - (max 20).")
            continue
        if id in epic_ids:
            problems.append("Epic " + id + " is listed twice.")
        if trim(to_str(get(epic, "name", ""))) == "":
            problems.append("Epic " + id + " needs a name.")
        epic_ids[id] = True

    if isset(doc, "tech_stack") and (not is_array(doc["tech_stack"]) or not is_array(get(doc["tech_stack"], "choices"))):
        problems.append("tech_stack must be an object with a choices list.")
    if isset(doc, "overview") and (not is_array(doc["overview"]) or (is_list(doc["overview"]) and not is_empty(doc["overview"]))):
        problems.append("overview must be an object.")
    glossary = get(doc, "glossary", [])
    if not is_array(glossary) or not is_list(glossary):
        problems.append("glossary must be a list.")
    else:
        for n, entry in enumerate(values(glossary)):
            if not is_array(entry) or trim(to_str(get(entry, "term", ""))) == "" or trim(to_str(get(entry, "definition", ""))) == "":
                problems.append("Glossary entry #" + str(n + 1) + " needs a term and a definition.")

    items = get(doc, "work_items")
    if requirements_only(doc):
        # A requirements-only document (an exported catalogue): only its requirements are imported.
        if isset(doc, "work_items") and (not is_array(items) or not is_list(items)):
            problems.append("work_items must be a list.")
        return problems
    if not is_array(items) or not is_list(items) or is_empty(items):
        problems.append("work_items must be a non-empty list, or give a requirements object alone.")
        return problems
    items = values(items)
    ids: dict[str, int] = {}
    for item in items:
        if is_array(item) and isinstance(get(item, "id"), str):
            ids[item["id"]] = ids.get(item["id"], 0) + 1
    for n, item in enumerate(items):
        if not is_array(item):
            problems.append("Work item #" + str(n + 1) + " is not an object.")
            continue
        id = to_str(get(item, "id", ""))
        label = id if work_item_id_ok(id) else "Work item #" + str(n + 1)
        if not work_item_id_ok(id):
            problems.append(label + " needs an id like WI-001.")
        elif ids.get(id, 0) > 1:
            problems.append(id + " is listed more than once.")
        title = trim(to_str(get(item, "title", "")))
        if title == "" or text_length(title) > 250:
            problems.append(label + " needs a title of 1 to 250 characters.")
        if text_length(trim(to_str(get(item, "description", "")))) > 8000:
            problems.append(label + " description must be 8000 characters or fewer.")
        epic = to_str(get(item, "epic", ""))
        if epic != "" and epic_ids and epic not in epic_ids:
            problems.append(label + " names unknown epic " + epic + ".")
        if isset(item, "phase") and (not _is_int(item["phase"]) or item["phase"] < 0):
            problems.append(label + " phase must be a whole number of 0 or more.")
        if isset(item, "estimate_days") and not _is_int(item["estimate_days"]) and not _is_float(item["estimate_days"]):
            problems.append(label + " estimate_days must be a number.")
        deps = get(item, "depends_on", [])
        if not is_array(deps) or not is_list(deps):
            problems.append(label + " depends_on must be a list.")
            deps = []
        for dep in values(deps):
            if not isinstance(dep, str) or dep not in ids:
                problems.append(label + " depends on unknown item " + (dep if isinstance(dep, str) else "?") + ".")
            elif dep == id:
                problems.append(label + " depends on itself.")
        item_reqs: dict[str, bool] = {}
        if isset(item, "requirements"):
            if not string_list_ok(item["requirements"]) and not is_empty(item["requirements"]):
                problems.append(label + " requirements must be a list of requirement ids.")
            else:
                for rid in values(item["requirements"]):
                    if not requirement_id_ok(rid):
                        problems.append(label + " requirement " + rid + " is not a requirement id.")
                    elif catalogue and rid not in catalogue:
                        problems.append(label + " names requirement " + rid + ", which is not in the requirements list.")
                    elif rid in item_reqs:
                        problems.append(label + " lists requirement " + rid + " twice.")
                    item_reqs[rid] = True
        criteria = get(item, "acceptance_criteria")
        if not is_array(criteria) or not is_list(criteria) or is_empty(criteria):
            problems.append(label + " needs at least one acceptance criterion.")
            criteria = []
        ac_ids: dict[str, bool] = {}
        for c, ac in enumerate(values(criteria)):
            ac_label = label + " criterion #" + str(c + 1)
            if not is_array(ac):
                problems.append(ac_label + " is not an object.")
                continue
            ac_id = to_str(get(ac, "id", ""))
            if re.fullmatch(r"AC-[0-9]+", ac_id) is None:
                problems.append(ac_label + " needs an id like AC-1.")
            elif ac_id in ac_ids:
                problems.append(label + " lists " + ac_id + " twice.")
            ac_ids[ac_id] = True
            for field in ("criterion", "verification", "threshold"):
                if not isinstance(get(ac, field), str) or trim(ac[field]) == "":
                    problems.append(ac_label + " needs a " + field + ".")
            if isset(ac, "covers"):
                if not string_list_ok(ac["covers"]) and not is_empty(ac["covers"]):
                    problems.append(ac_label + " covers must be a list of requirement ids.")
                else:
                    for rid in values(ac["covers"]):
                        if rid not in item_reqs:
                            problems.append(label + " " + ac_id + " covers " + rid + ", which is not one of the item's requirements.")
        if isset(item, "context"):
            context = item["context"]
            if not is_array(context) or (is_list(context) and not is_empty(context)):
                problems.append(label + " context must be an object.")
            else:
                for field in ("short_name", "why", "provides"):
                    if isset(context, field) and not isinstance(context[field], str):
                        problems.append(label + " context." + field + " must be text.")
                if isset(context, "terms") and not string_list_ok(context["terms"]):
                    problems.append(label + " context.terms must be a list of terms.")
        if isset(item, "goal") and not isinstance(item["goal"], str):
            problems.append(label + " goal must be text.")
        for field in ("decisions", "done_looks_like", "human_checks"):
            if isset(item, field) and not string_list_ok(item[field]) and not is_empty(item[field]):
                problems.append(label + " " + field + " must be a list of text.")
        if isset(item, "definition_of_done") and not is_array(item["definition_of_done"]):
            problems.append(label + " definition_of_done must be a list.")
    if not problems:
        cycle = work_item_cycle(items)
        if cycle is not None:
            problems.append("Dependency cycle: " + " -> ".join(cycle) + ".")
    return problems


def requirements_only(doc: Any) -> bool:
    """True for a document that carries a requirements object and no work items (missing or an empty list).
    Importing one merges its requirements into the catalogue and changes nothing else."""
    if not isset(doc, "requirements"):
        return False
    items = get(doc, "work_items")
    return items is None or (is_array(items) and is_empty(items))


def work_item_cycle(items: list[dict]) -> list[str] | None:
    """The cycle path, or None when there is none."""
    deps: dict[str, list[str]] = {}
    for item in items:
        deps[to_str(item["id"])] = [to_str(d) for d in values(get(item, "depends_on", []))]
    state: dict[str, int] = {}
    path: list[str] = []

    def visit(id: str) -> list[str] | None:
        if state.get(id, 0) == 1:
            start = path.index(id)
            return path[start:] + [id]
        if state.get(id, 0) == 2:
            return None
        state[id] = 1
        path.append(id)
        for dep in deps.get(id, []):
            found = visit(dep)
            if found is not None:
                return found
        path.pop()
        state[id] = 2
        return None

    limit = sys.getrecursionlimit()
    if limit < len(deps) * 2 + 100:
        sys.setrecursionlimit(len(deps) * 2 + 100)
    for id in list(deps.keys()):
        found = visit(to_str(id))
        if found is not None:
            return found
    return None


def parse_work_items_json(json_text: str) -> dict:
    try:
        doc = coerce.json_decode_or_raise(json_text, 64)
    except ValueError as e:
        raise ValueError("The work items file is not valid JSON: " + str(e)) from None
    if not is_array(doc):
        raise ValueError("The work items file must be a JSON object.")
    if isinstance(doc, list):
        doc = coerce.as_map(doc)
    problems = work_items_problems(doc)
    if problems:
        shown = problems[:20]
        more = " (and " + str(len(problems) - 20) + " more)" if len(problems) > 20 else ""
        raise ValueError("The work items file was not imported. " + " ".join(shown) + more)
    return doc


def import_work_items(db: Connection, doc: dict, project_id: int = 0) -> dict:
    """Create or refresh work item tickets from a checked document. One transaction.

    New items become todo. Items that are todo or need_help get the new content and keep their status.
    Items that are in_progress, in_review, or done are left alone. Nothing is deleted.
    """
    from .reqcatalog import merge_imported_requirements, requirement_catalogue

    problems = work_items_problems(doc)
    if problems:
        raise ValueError(" ".join(problems[:20]))
    result: dict[str, Any] = {"created": [], "updated": [], "unchanged": [], "skipped": {}, "missing": [], "epics": 0,
                              "requirements": {"added": [], "updated": [], "unchanged": [], "removed": []}}
    now = now_iso()
    if requirements_only(doc):
        from .reqcatalog import merge_requirements_only, store_requirement_catalogue

        with transaction(db):
            lock_project(db, project_id)
            existing = requirement_catalogue(db, project_id)
            from_file = work_items_requirements(doc)
            merged = merge_requirements_only(from_file, existing)
            result["requirements"] = requirement_changes(from_file, existing, merged)
            store_requirement_catalogue(db, project_id, merged)
        result["requirements_only"] = True
        return result
    with transaction(db):
        lock_project(db, project_id)
        for n, epic in enumerate(values(get(doc, "epics", []))):
            human = _human_approval_flag(get(epic, "human_approval", 0))
            db.execute(
                """INSERT INTO epics (project_id, epic_id, name, description, sort_order, human_approval)
                 VALUES (:project, :id, :name, :description, :sort, :human)
                 ON CONFLICT(project_id, epic_id) DO UPDATE SET name = excluded.name, description = excluded.description,
                 sort_order = excluded.sort_order, human_approval = excluded.human_approval""",
                {
                    "project": project_id,
                    "id": to_str(epic["id"]),
                    "name": trim(to_str(epic["name"])),
                    "description": trim(to_str(get(epic, "description", ""))),
                    "sort": n,
                    "human": human,
                },
            )
            result["epics"] += 1

        existing = requirement_catalogue(db, project_id)
        from_file = work_items_requirements(doc)
        merged = merge_imported_requirements(from_file, existing)
        result["requirements"] = requirement_changes(from_file, existing, merged)
        meta = {
            "project": to_str(get(doc, "project", "")),
            "version": to_str(get(doc, "version", "")),
            "conventions": _json(get(doc, "conventions", EMPTY_OBJECT)),
            "global_definition_of_done": _json(values(get(doc, "global_definition_of_done", []))),
            "glossary": _json(values(get(doc, "glossary", []))),
            "overview": _json(get(doc, "overview", EMPTY_OBJECT)),
            "tech_stack": _json(get(doc, "tech_stack", EMPTY_OBJECT)),
            "requirements": _json(merged if merged else EMPTY_OBJECT),
            "imported_at": now,
        }
        for k, v in meta.items():
            db.execute(
                """INSERT INTO work_item_meta (project_id, meta_key, value) VALUES (:project, :k, :v)
                 ON CONFLICT(project_id, meta_key) DO UPDATE SET value = excluded.value""",
                {"project": project_id, "k": k, "v": to_str(v)},
            )

        seen: dict[str, bool] = {}
        for n, item in enumerate(values(doc["work_items"])):
            key = to_str(item["id"])
            seen[key] = True
            spec = _json(item)
            fields = {
                "key": key,
                "summary": trim(re.sub(r"\s+", " ", to_str(item["title"]), flags=re.A)),
                "description": trim(to_str(get(item, "description", ""))),
                "now": now,
                "epic": to_str(get(item, "epic", "")),
                "phase": coerce.to_int(item["phase"]) if isset(item, "phase") else None,
                "priority": to_str(get(item, "priority", "")),
                "estimate": coerce.to_float(item["estimate_days"]) if isset(item, "estimate_days") else None,
                "depends": ",".join(to_str(d) for d in values(get(item, "depends_on", []))),
                "sort": n,
                "spec": spec,
                "project": project_id,
                "human_approval": _human_approval_flag(get(item, "human_approval", 0)),
            }
            if fetch_one(db, "SELECT project_id FROM tickets WHERE ticket_key = :key AND project_id != :project",
                         {"key": key, "project": project_id}):
                raise ValueError(key + " is already on another project.")
            existing = fetch_one(
                db,
                "SELECT status, spec, summary, description FROM tickets WHERE ticket_key = :key AND project_id = :project",
                {"key": key, "project": project_id},
            )
            if not existing:
                db.execute(
                    """INSERT INTO tickets (
                        ticket_key, summary, description, status, help_note, pr_urls, evidence, created_at, updated_at, project_id,
                        work_item_id, epic, phase, priority, estimate_days, depends_on, sort_order, spec, human_approval
                    ) VALUES (
                        :key, :summary, :description, 'todo', '', '', '', :now, :now, :project,
                        :key, :epic, :phase, :priority, :estimate, :depends, :sort, :spec, :human_approval
                    )""",
                    fields,
                )
                result["created"].append(key)
                continue
            status = to_str(existing["status"])
            if status not in ("todo", "need_help"):
                result["skipped"][key] = status
                continue
            if existing["spec"] == spec and existing["summary"] == fields["summary"] and existing["description"] == fields["description"]:
                result["unchanged"].append(key)
                continue
            db.execute(
                """UPDATE tickets SET summary = :summary, description = :description, updated_at = :now,
                    work_item_id = :key, epic = :epic, phase = :phase, priority = :priority, estimate_days = :estimate,
                    depends_on = :depends, sort_order = :sort, spec = :spec, human_approval = :human_approval
                 WHERE ticket_key = :key AND project_id = :project AND status IN ('todo', 'need_help')""",
                fields,
            )
            result["updated"].append(key)
        for row in fetch_all(db, "SELECT ticket_key FROM tickets WHERE work_item_id != '' AND project_id = :project ORDER BY sort_order ASC",
                             {"project": project_id}):
            if row["ticket_key"] not in seen:
                result["missing"].append(to_str(row["ticket_key"]))
    return result


def requirement_changes(from_file: dict, existing: dict, merged: dict) -> dict[str, list[str]]:
    """What an import does to the catalogue: ids the file adds, changes (an id the file defines that was
    different, or was added on the board), leaves as they were, and drops (earlier-file ids a full import left out)."""
    out: dict[str, list[str]] = {"added": [], "updated": [], "unchanged": [], "removed": []}
    for rid, req in from_file.items():
        if rid not in existing:
            out["added"].append(rid)
        elif dict(existing[rid]) != dict(req):
            out["updated"].append(rid)
        else:
            out["unchanged"].append(rid)
    out["removed"] = [rid for rid in existing if rid not in merged]
    return out


def preview_import(db: Connection, doc: dict, project_id: int = 0) -> dict:
    """What import_work_items would do, with nothing changed: it runs and is rolled back."""
    if db.in_transaction:
        raise RuntimeError("An import is checked outside any other transaction.")
    db.execute("BEGIN")
    try:
        return import_work_items(db, doc, project_id)
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")


def requirement_counts_text(changes: dict) -> str:
    parts = [str(len(changes.get("added", []))) + " added", str(len(changes.get("updated", []))) + " updated",
             str(len(changes.get("unchanged", []))) + " unchanged"]
    if changes.get("removed"):
        parts.append(str(len(changes["removed"])) + " removed (" + ", ".join(changes["removed"]) + ")")
    return ", ".join(parts)


def import_summary(result: dict) -> str:
    changes = result.get("requirements") or {}
    if result.get("requirements_only"):
        return "Imported requirements: " + requirement_counts_text(changes) + "."
    parts = [
        str(len(result["created"])) + " created",
        str(len(result["updated"])) + " updated",
        str(len(result["unchanged"])) + " unchanged",
        str(len(result["skipped"])) + " left alone (in progress, in review, or done)",
        str(result["epics"]) + " epics",
    ]
    if any(changes.get(k) for k in ("added", "updated", "unchanged", "removed")):
        parts.append("requirements " + requirement_counts_text(changes))
    text = "Imported work items: " + ", ".join(parts) + "."
    if result["missing"]:
        text += " Not in the file but still on the board: " + ", ".join(result["missing"]) + "."
    return text


def import_cli(argv: list[str], stdout=None, stderr=None) -> int:
    """bin/import.php. argv[0] is the program name. Returns the exit code.

    import.php                      uses WORK_ITEMS_PATH, default work-items.json in the app root
    import.php --file path.json
    import.php --check              validate only, change nothing
    """
    from ..config import app_root, boot
    from ..db import open_database
    from .projects import list_projects, project_by_id

    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    try:
        boot()
        file = env_value("WORK_ITEMS_PATH", app_root() + "/work-items.json")
        check_only = False
        project_arg = 0
        i = 1
        while i < len(argv):
            if argv[i] == "--file" and i + 1 < len(argv):
                i += 1
                file = argv[i]
            elif argv[i] == "--project" and i + 1 < len(argv):
                i += 1
                project_arg = coerce.to_int(argv[i])
            elif argv[i] == "--check":
                check_only = True
            else:
                raise ValueError("Usage: import.php [--file PATH] [--project ID] [--check]")
            i += 1
        if not os.path.isfile(file):
            raise ValueError("Work items file not found: " + file)
        with open(file, encoding="utf-8") as fh:
            doc = parse_work_items_json(fh.read())
        if check_only:
            stdout.write("OK: " + str(len(values(get(doc, "work_items", [])))) + " work items, " + str(len(values(get(doc, "epics", []))))
                         + " epics. Nothing imported.\n")
            return 0
        db = open_database()
        try:
            if project_arg > 0:
                if project_by_id(db, project_arg) is None:
                    raise ValueError("That project does not exist.")
                project_id = project_arg
            else:
                projects = list_projects(db)
                if len(projects) > 1:
                    raise ValueError("Pass --project ID when more than one project exists.")
                project_id = int(projects[0]["id"]) if len(projects) == 1 else 0
            stdout.write(import_summary(import_work_items(db, doc, project_id)) + "\n")
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001 - the CLI prints every error, like the PHP catch (Throwable)
        stderr.write(str(e) + "\n")
        return 1
    return 0


def ticket_dependencies(ticket: dict) -> list[str]:
    raw = trim(to_str(get(ticket, "depends_on", "")))
    if raw == "":
        return []
    return [d for d in (trim(p) for p in raw.split(",")) if d != ""]


def dependency_blockers(ticket: dict, status_by_key: dict[str, str]) -> dict[str, str]:
    """Dependencies of the ticket that are not done, as key => status ('missing' when no such ticket)."""
    blockers: dict[str, str] = {}
    for dep in ticket_dependencies(ticket):
        status = status_by_key.get(dep, "missing")
        if status != "done":
            blockers[dep] = status
    return blockers


def ticket_status_map(db: Connection) -> dict[str, str]:
    return {to_str(r["ticket_key"]): to_str(r["status"]) for r in fetch_all(db, "SELECT ticket_key, status FROM tickets")}


def list_epics(db: Connection, project_id: int = 0) -> dict[str, dict]:
    rows = fetch_all(db, """SELECT epic_id, name, description, human_approval FROM epics
                            WHERE project_id = :project ORDER BY sort_order ASC, epic_id ASC""",
                     {"project": project_id})
    return {to_str(r["epic_id"]): r for r in rows}


def epic_human_approval(db: Connection, project_id: int, epic_id: str) -> bool:
    if epic_id == "":
        return False
    row = fetch_one(db, "SELECT human_approval FROM epics WHERE project_id = :p AND epic_id = :id",
                    {"p": project_id, "id": epic_id})
    return row is not None and coerce.to_int(row.get("human_approval") or 0) == 1


def _human_approval_flag(value: Any) -> int:
    if value is True or value in (1, "1", "true", "yes", "on"):
        return 1
    return 0


def work_item_meta(db: Connection, project_id: int = 0) -> dict[str, str]:
    rows = fetch_all(db, "SELECT meta_key, value FROM work_item_meta WHERE project_id = :project", {"project": project_id})
    return {to_str(r["meta_key"]): to_str(r["value"]) for r in rows}


def ticket_spec(ticket: dict) -> dict | None:
    spec = to_str(get(ticket, "spec", ""))
    if spec == "":
        return None
    decoded = coerce.json_decode(spec)
    if isinstance(decoded, list):
        return coerce.as_map(decoded)
    return decoded if isinstance(decoded, dict) else None


def ticket_acceptance_ids(ticket: dict) -> list[str]:
    spec = ticket_spec(ticket)
    ids = []
    for ac in values(get(spec, "acceptance_criteria", [])):
        if is_array(ac) and isinstance(get(ac, "id"), str):
            ids.append(ac["id"])
    return ids


def work_item_prompt_block(spec: dict, epic: dict | None, meta: dict[str, str]) -> str:
    """Everything the agent needs about a work item: the item, its epic, and the backlog-wide rules. Pure."""
    lines: list[str] = []
    id = to_str(get(spec, "id", ""))
    project = to_str(get(meta, "project", ""))
    lines.append(f"This ticket is work item {id} from the backlog" + (" of " + project if project != "" else "") + ".")
    if epic is not None:
        lines.append("Epic (for reference only, it does not change what to build): " + to_str(epic["epic_id"]) + " " + to_str(epic["name"])
                     + (" - " + to_str(epic["description"]) if epic["description"] != "" else ""))
    facts = []
    if isset(spec, "phase"):
        facts.append("phase " + str(coerce.to_int(spec["phase"])))
    if get(spec, "priority", "") != "":
        facts.append("priority " + to_str(spec["priority"]))
    if isset(spec, "estimate_days"):
        facts.append("estimate " + to_str(spec["estimate_days"]) + " days")
    if facts:
        lines.append(coerce.ucfirst(", ".join(facts)) + ".")
    if isinstance(get(spec, "goal"), str) and spec["goal"] != "":
        lines.append("")
        lines.append("Goal (what exists when this ticket is done): " + spec["goal"])
    context = spec["context"] if is_array(get(spec, "context")) else {}
    if get(context, "why", "") != "":
        lines.append("")
        lines.append("Why this item exists: " + to_str(context["why"]))
    if get(context, "provides", "") != "":
        lines.append("What it must hand to later items: " + to_str(context["provides"]))
    builds = get(context, "builds_on") if is_array(get(context, "builds_on")) else []
    if not is_empty(builds):
        lines.append("")
        lines.append("Builds on (these items are done; use what they provide instead of rebuilding it):")
        for b in values(builds):
            if is_array(b):
                lines.append("- " + to_str(get(b, "id", "")) + " " + to_str(get(b, "title", "")) + ": " + to_str(get(b, "provides", "")))
    else:
        deps = get(spec, "depends_on", [])
        if is_array(deps) and not is_empty(deps):
            lines.append("Depends on (all done): " + ", ".join(to_str(d) for d in values(deps)) + ".")
    needed = get(context, "needed_by") if is_array(get(context, "needed_by")) else []
    if not is_empty(needed):
        lines.append("")
        lines.append("Needed by (later items that rely on this one, so keep its interfaces usable by them):")
        for u in values(needed):
            if is_array(u):
                lines.append("- " + to_str(get(u, "id", "")) + " " + to_str(get(u, "title", "")))
    terms = get(context, "terms") if is_array(get(context, "terms")) else []
    glossary = coerce.json_decode(get(meta, "glossary", "[]"))
    if not is_empty(terms) and is_array(glossary):
        term_values = values(terms)
        defs = []
        for entry in values(glossary):
            if is_array(entry) and _in_strict(get(entry, "term"), term_values):
                defs.append(to_str(entry["term"]) + ": " + to_str(get(entry, "definition", "")))
        if defs:
            lines.append("")
            lines.append("Terms used in this item:")
            for d in defs:
                lines.append("- " + d)

    def add_list(title: str, items: Any) -> None:
        if not is_array(items) or is_empty(items):
            return
        lines.append("")
        lines.append(title + ":")
        for value in values(items):
            lines.append("- " + (value if isinstance(value, str) else _json(value)))

    req_ids = item_requirement_ids(spec)
    if req_ids:
        catalogue = coerce.json_decode(get(meta, "requirements", "{}"))
        catalogue = catalogue if is_array(catalogue) else {}
        lines.append("")
        lines.append("Requirements this item delivers, from the specification. Build each one completely; the acceptance criteria below say how each is proved:")
        for rid in req_ids:
            entry = get(catalogue, rid)
            text = to_str(get(entry, "text", "")) if is_array(entry) else ""
            lines.append("- " + rid + (": " + text if text != "" else ""))
        lines.append("The pull request body must have a `## Requirements` section that names every requirement ("
                     + ", ".join(req_ids) + ") and says how it is met and which criterion proves it. The report command refuses done without it.")
    add_list("Decisions already made (follow them; if one cannot work, stop with need_help and say why instead of choosing something else)",
             get(spec, "decisions", []))
    scope = get(spec, "scope")
    add_list("In scope", get(scope, "in", []))
    add_list("Out of scope (do not build)", get(scope, "out", []))
    add_list("Deliverables", get(spec, "deliverables", []))
    add_list("Agent tools this item registers", get(spec, "registers_tools", []))
    add_list("Persisted entities this item adds", get(spec, "persists_entities", []))

    lines.append("")
    lines.append("Acceptance criteria. Each one must be verified by its stated method and meet its threshold:")
    for ac in values(get(spec, "acceptance_criteria", [])):
        covers = criterion_covers(ac)
        lines.append("- " + to_str(get(ac, "id")) + (" (proves " + ", ".join(covers) + ")" if covers else "") + ": " + to_str(get(ac, "criterion")))
        lines.append("  Verification: " + to_str(get(ac, "verification")))
        lines.append("  Threshold: " + to_str(get(ac, "threshold")))
    metrics = []
    for m in values(get(spec, "metrics", [])):
        if is_array(m):
            metrics.append(to_str(get(m, "name", "")) + ": " + to_str(get(m, "target", ""))
                           + (" (measured by " + to_str(m["how_measured"]) + ")" if isset(m, "how_measured") else ""))
    add_list("What done looks like (a reviewer will run these)", get(spec, "done_looks_like", []))
    add_list("Human checks (a person does these after your pull request; prepare exactly what each one asks for, then report done; they do not block done)",
             get(spec, "human_checks", []))
    add_list("Metrics", metrics)
    add_list("Definition of done for this item", get(spec, "definition_of_done", []))
    global_dod = coerce.json_decode(get(meta, "global_definition_of_done", "[]"))
    add_list("Definition of done for every item", global_dod if is_array(global_dod) else [])
    stack = coerce.json_decode(get(meta, "tech_stack", "{}"))
    if is_array(stack) and is_array(get(stack, "choices")) and not is_empty(stack["choices"]):
        lines.append("")
        lines.append("Project tech stack (fixed for every ticket" + (". " + to_str(stack["note"]) if isset(stack, "note") else "") + "):")
        for choice in values(stack["choices"]):
            if is_array(choice):
                lines.append("- " + to_str(get(choice, "area", "")) + ": " + to_str(get(choice, "choice", "")))
    conventions = coerce.json_decode(get(meta, "conventions", "{}"))
    if is_array(conventions) and not is_empty(conventions):
        lines.append("")
        lines.append("Backlog conventions (reference hardware, verification methods, dataset and threshold rules):")
        lines.append(coerce.json_encode(conventions, unescaped_slashes=True, unescaped_unicode=True, pretty=True))
    return "\n".join(lines) + "\n"


def _in_strict(needle: Any, haystack: list) -> bool:
    """in_array(..., true): same type and value."""
    return any(type(x) is type(needle) and x == needle for x in haystack)


def acceptance_body_problems(ac_ids: list[str], bodies: list[str]) -> list[str]:
    """Pull request body rule for a work item: a "## Acceptance criteria" heading and every AC id mentioned."""
    if not ac_ids:
        return []
    for body in bodies:
        body = to_str(body)
        if not re.search(r"^## Acceptance criteria[ \t\r]*$", body, re.M | re.I | re.A):
            continue
        missing = [ac for ac in ac_ids if not re.search(r"(?<![A-Za-z0-9-])" + re.escape(ac) + r"(?![0-9])", body)]
        if not missing:
            return []
        return ["The ## Acceptance criteria section must say how each criterion was verified. Missing: " + ", ".join(missing) + "."]
    return ["The pull request body needs a ## Acceptance criteria section that covers " + ", ".join(ac_ids) + "."]


def ticket_requirement_ids(ticket: dict) -> list[str]:
    spec = ticket_spec(ticket)
    return [] if spec is None else item_requirement_ids(spec)


def requirement_body_problems(req_ids: list[str], bodies: list[str]) -> list[str]:
    """Pull request body rule for a work item with requirements: a "## Requirements" heading and every id in it."""
    if not req_ids:
        return []
    for body in bodies:
        body = to_str(body)
        m = re.search(r"^## Requirements[ \t\r]*$(.*?)(?=^## |\Z)", body, re.M | re.S | re.I | re.A)
        if not m:
            continue
        section = m.group(1)
        missing = [rid for rid in req_ids if not re.search(r"(?<![A-Za-z0-9-])" + re.escape(rid) + r"(?![0-9A-Za-z])", section)]
        if not missing:
            return []
        return ["The ## Requirements section must say how each requirement is met. Missing: " + ", ".join(missing) + "."]
    return ["The pull request body needs a ## Requirements section that covers " + ", ".join(req_ids) + "."]


def requirement_coverage(catalogue: dict, tickets: list[dict]) -> dict[str, dict]:
    """Coverage of the project's requirement catalogue by its tickets.

    Each requirement gets its tickets (key, status, the criteria that prove it) and a rolled-up state:
    none (no ticket), todo, in_progress (some work started), in_review, done (every ticket done).
    """
    out: dict[str, dict] = {}
    for rid, req in coerce.items(catalogue):
        out[to_str(rid)] = {"requirement": req, "tickets": [], "state": "none"}
    for ticket in tickets:
        spec = ticket_spec(ticket)
        if spec is None:
            continue
        for rid in item_requirement_ids(spec):
            if rid not in out:
                out[rid] = {"requirement": {"text": "", "kind": "", "priority": "", "source": ""}, "tickets": [], "state": "none"}
            criteria = []
            for ac in values(get(spec, "acceptance_criteria", [])):
                if is_array(ac) and rid in criterion_covers(ac):
                    criteria.append(to_str(ac["id"]))
            out[rid]["tickets"].append({"key": to_str(ticket["ticket_key"]), "status": to_str(ticket["status"]), "criteria": criteria})
    for rid, row in out.items():
        statuses = [t["status"] for t in row["tickets"]]
        if not statuses:
            continue
        done = sum(1 for s in statuses if s == "done")
        state = "todo"
        if done == len(statuses):
            state = "done"
        elif any(s not in ("done", "in_review", "todo", "human_approval") for s in statuses) or done > 0:
            state = "in_progress"
        elif "in_review" in statuses or "human_approval" in statuses:
            state = "in_review" if not any(s in ("todo", "human_approval") for s in statuses) else "in_progress"
        row["state"] = state
    return out


def project_skill_path() -> str:
    """The project skill path inside the checkout, or '' when the check is off (PROJECT_SKILL_PATH=none)."""
    value = env_value("PROJECT_SKILL_PATH", ".cursor/skills/project/SKILL.md")
    return "" if coerce.lower(value) == "none" else value.lstrip("/")


def branch_changed_files(repo: str, base: str) -> list[str] | None:
    """Files changed on the current branch compared with the base branch, or None when git cannot tell."""
    if re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", base) is None:
        return None
    for ref in ("origin/" + base, base):
        try:
            done = subprocess.run(["git", "-C", repo, "diff", "--name-only", ref + "...HEAD"],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            return [f for f in (trim(line) for line in done.stdout.split("\n")) if f != ""]
    return None


def project_skill_problems(changed: list[str] | None, skill_path: str) -> list[str]:
    """The branch must change the project skill, so the skill grows with the code."""
    if skill_path == "":
        return []
    if changed is None:
        return ["Could not list the files changed on this branch, so the project skill update could not be checked."]
    if skill_path not in changed:
        return ["The branch does not update " + skill_path + ". Record what this ticket added or changed in the project skill, commit it, and report again."]
    return []

