"""Data for the map page (src/map.php): the backlog overview, every work item with its live status, epics,
the glossary and the critical path. Read only. The HTML of public/map.php is not ported."""

from __future__ import annotations

from typing import Any

from .. import coerce
from ..db import Connection, fetch_all
from ..coerce import get, is_array, to_float, to_int, to_str, values
from .workitems import list_epics, ticket_dependencies, ticket_spec, work_item_meta


def critical_path(items: dict[str, dict]) -> dict[str, Any]:
    """Longest chain of dependencies by estimate. Pure.

    items: {id: {"d": float, "dep": [ids]}}. Returns {"days": float, "path": [ids]}."""
    memo: dict[str, dict[str, Any]] = {}

    def longest(id: str, seen: dict[str, bool]) -> dict[str, Any]:
        if id in memo:
            return memo[id]
        best: dict[str, Any] = {"days": 0.0, "path": []}
        for dep in values(get(get(items, id, {}), "dep", [])):
            if dep not in items or dep in seen:
                continue
            candidate = longest(dep, {**seen, id: True})
            if candidate["days"] > best["days"]:
                best = candidate
        memo[id] = {"days": best["days"] + to_float(get(get(items, id, {}), "d", 0)), "path": best["path"] + [id]}
        return memo[id]

    result: dict[str, Any] = {"days": 0.0, "path": []}
    for id in items:
        candidate = longest(str(id), {})
        if candidate["days"] > result["days"]:
            result = candidate
    return result


def map_view_data(db: Connection, project_id: int = 0) -> dict[str, Any]:
    meta = work_item_meta(db, project_id)
    items: dict[str, dict] = {}
    rows = fetch_all(db, "SELECT * FROM tickets WHERE work_item_id != '' AND project_id = :project ORDER BY sort_order ASC, id ASC",
                     {"project": project_id})
    for row in rows:
        spec = ticket_spec(row)
        if spec is None:
            continue
        ctx = spec["context"] if is_array(get(spec, "context")) else {}
        key = to_str(row["ticket_key"])
        terms = get(ctx, "terms", [])
        items[key] = {
            "id": key,
            "t": to_str(row["summary"]),
            "s": to_str(get(ctx, "short_name", row["summary"])),
            "e": to_str(row["epic"]),
            "p": 0 if row["phase"] is None else to_int(row["phase"]),
            "d": 0.0 if row["estimate_days"] is None else to_float(row["estimate_days"]),
            "pr": to_str(row["priority"]),
            "st": to_str(row["status"]),
            "dep": ticket_dependencies(row),
            "nb": [],
            "goal": spec["goal"] if isinstance(get(spec, "goal"), str) else "",
            "why": to_str(get(ctx, "why", "")),
            "pv": to_str(get(ctx, "provides", "")),
            "terms": [t for t in values(terms) if isinstance(t, str)],
            "ac": len(values(get(spec, "acceptance_criteria", []))),
        }
    for id, item in items.items():
        for dep in item["dep"]:
            if dep in items:
                items[dep]["nb"].append(id)
    epics = {id: to_str(epic["name"]) for id, epic in list_epics(db, project_id).items()}
    glossary = coerce.json_decode(meta.get("glossary", "[]"))
    overview = coerce.json_decode(meta.get("overview", "{}"))
    stack = coerce.json_decode(meta.get("tech_stack", "{}"))
    critical = critical_path(items)
    return {
        "project": meta.get("project", ""),
        "version": meta.get("version", ""),
        "imported_at": meta.get("imported_at", ""),
        "overview": overview if is_array(overview) else {},
        "tech_stack": stack if is_array(stack) else {},
        "epics": epics,
        "glossary": values(glossary) if is_array(glossary) else [],
        "items": list(items.values()),
        "critical": critical["path"],
        "critical_days": critical["days"],
        "project_id": project_id,
    }


def days_label(days: float) -> str:
    """Format a day count without trailing zeros: 4.0 -> "4", 1.5 -> "1.5"."""
    return coerce.number_format(days, 1).rstrip("0").rstrip(".")
