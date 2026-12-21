"""map.php: the whole imported backlog of a project, as data."""

from __future__ import annotations


from fastapi import APIRouter, Request

from ...db import Connection
from ... import coerce
from ..deps import SIGNED_IN, Db, ok, require_project_member
from ..openapi import MEMBER, SIGNED_IN_ERRORS, describe

router = APIRouter(prefix="/api/projects", tags=["map"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)


@router.get("/{project_id}/map", summary="The project map", description=describe(MEMBER))
def map_data(project_id: int, request: Request, db: Connection = Db):
    """map_view_data() plus the figures map.php computed on the page."""
    from ...services.map import days_label, map_view_data

    require_project_member(db, request, project_id, remember=True)
    data = map_view_data(db, project_id)
    counts = {"todo": 0, "in_progress": 0, "in_review": 0, "human_approval": 0, "need_help": 0, "done": 0}
    days = 0.0
    for item in data["items"]:
        counts[item["st"]] = counts.get(item["st"], 0) + 1
        days += float(item["d"])
    overview = data.get("overview")
    phase_titles: dict[str, str] = {}
    for phase in coerce.values(coerce.get(overview, "phases", []) if isinstance(overview, dict) else []):
        if isinstance(phase, dict) and "phase" in phase:
            phase_titles[str(coerce.to_int(phase["phase"]))] = str(phase.get("title") or "")
    return ok({
        **data,
        "counts": counts,
        "total_days": days,
        "total_days_label": days_label(days),
        "critical_days_label": days_label(float(data["critical_days"])),
        "phase_titles": phase_titles,
        "phase_numbers": sorted({int(i["p"]) for i in data["items"]}),
    })
