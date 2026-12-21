"""Exporting a project's requirements or backlog, and importing that file into another instance
(services/backlog_export.py, the requirements-only import, and the export endpoints)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re

from _api_fixtures import (  # noqa: F401 (fixtures)
    client,
    env,
    join_and_approve,
    login_as,
    make_project,
    new_client,
    sign_in,
)
from _core_fixtures import project_storage, sample_with_requirements  # noqa: F401

from ticket_runner.config import app_root
from ticket_runner.db import memory_db
from ticket_runner.services.backlog_export import export_backlog, export_filename, export_requirements, project_slug
from ticket_runner.services.projects import create_project
from ticket_runner.services.reqcatalog import add_requirement, requirement_catalogue
from ticket_runner.services.tickets import create_ticket_from_form, save_ticket_edit
from ticket_runner.services.workitems import (
    import_summary,
    import_work_items,
    list_epics,
    parse_work_items_json,
    preview_import,
    work_item_meta,
    work_items_problems,
)


SAMPLE_BACKLOG = Path(__file__).resolve().parent / "fixtures" / "sample-work-items.json"


def _project(db, name="Shop", prefix="S") -> int:
    return int(create_project(db, name, "", "main", "", prefix)["id"])


def _sample_backlog() -> dict:
    """A full backlog with every kind of field (tests/fixtures/sample-work-items.json)."""
    return json.loads(SAMPLE_BACKLOG.read_text(encoding="utf-8"))


def _wire(doc: dict) -> dict:
    """The document as it travels: encoded, then read back the way the import endpoint reads it."""
    from ticket_runner import coerce

    return parse_work_items_json(coerce.json_encode(doc, unescaped_slashes=True, unescaped_unicode=True, pretty=True))


def _plain(value: object) -> object:
    """As JSON reads it back (the empty-object marker becomes {}; 2 and 2.0 are the same number)."""
    from ticket_runner import coerce

    return json.loads(coerce.json_encode(value))


def _without_export_meta(doc: dict) -> dict:
    doc = copy.deepcopy(_plain(doc))
    doc.pop("exported_from", None)
    doc.pop("excluded", None)
    for req in (doc.get("requirements") or {}).values():
        req.pop("origin", None)
    return doc


def _same(a: object, b: object) -> bool:
    return _plain(a) == _plain(b)


def _criterion(id: str, covers: str = "") -> dict:
    return {"id": id, "criterion": "It shows.", "verification": "unit: tests/x.py", "threshold": "100%", "covers": covers}


# --- export, then validate ---------------------------------------------------------------------------------------

def test_a_full_backlog_exports_as_a_valid_document_and_round_trips_into_a_fresh_instance():
    original = _sample_backlog()
    a = memory_db()
    pa = _project(a)
    import_work_items(a, original, pa)
    a.execute("UPDATE tickets SET status = 'done' WHERE ticket_key = :k", {"k": original["work_items"][0]["id"]})
    exported = export_backlog(a, pa)
    assert work_items_problems(_wire(exported)) == []
    assert exported["excluded"] == [] and exported["exported_from"]["project"] == "Shop"
    assert [i["id"] for i in exported["work_items"]] == [i["id"] for i in original["work_items"]]
    for key in ("project", "version", "overview", "conventions", "global_definition_of_done", "glossary", "tech_stack"):
        assert _same(exported[key], original[key]), key
    assert _same(exported["epics"], [{"id": e["id"], "name": e["name"], "description": e.get("description", "")}
                                     for e in original["epics"]])
    for item, source in zip(exported["work_items"], original["work_items"]):
        for key, value in source.items():
            assert _same(item.get(key), value), item["id"] + " " + key
        assert "status" not in item

    # Instance B: a fresh database. Everything starts as to do, and exporting it again gives the same file.
    b = memory_db()
    pb = _project(b, "Copy", "C")
    result = import_work_items(b, _wire(exported), pb)
    assert len(result["created"]) == len(original["work_items"])
    assert {r["status"] for r in b.execute("SELECT status FROM tickets").fetchall()} == {"todo"}
    again = export_backlog(b, pb)
    assert _same(_without_export_meta(again), _without_export_meta(exported))
    assert list(list_epics(b, pb)) == [e["id"] for e in original["epics"]]


def _board_project():
    """Instance A: the sample backlog with requirements, a requirement added on the board, an edited work item,
    a board ticket S-1 with criteria that WI-003 depends on, and a plain board ticket S-2."""
    db = memory_db()
    pid = _project(db)
    import_work_items(db, sample_with_requirements(), pid)
    add_requirement(db, pid, {"kind": "functional", "area": "RSK", "text": "Score a risk.", "priority": "must", "source": "Call"})
    s1 = create_ticket_from_form(db, {"summary": "Risk score", "description": "Score it.", "requirements": "FR-RSK-01",
                                      "criteria": [_criterion("AC-1", "FR-RSK-01")]}, "S", pid)
    s2 = create_ticket_from_form(db, {"summary": "Fix the logo"}, "S", pid)
    assert (s1, s2) == ("S-1", "S-2")
    wi3 = db.execute("SELECT * FROM tickets WHERE ticket_key = 'WI-003'").fetchone()
    save_ticket_edit(db, "WI-003", {"summary": "Vault v2", "description": "Tokens, rotated.", "epic": wi3["epic"], "phase": "1",
                                    "priority": "should", "estimate": "4", "depends_on": ["WI-001", "S-1"],
                                    "requirements": "FR-RSK-01, TR-01",
                                    "criteria": [_criterion("AC-1", "FR-RSK-01"), _criterion("AC-2", "TR-01")]})
    return db, pid


def test_a_board_made_backlog_exports_valid_with_the_current_fields_and_leaves_out_board_tickets():
    db, pid = _board_project()
    doc = export_backlog(db, pid)
    assert work_items_problems(_wire(doc)) == []
    assert [i["id"] for i in doc["work_items"]] == ["WI-001", "WI-002", "WI-003"]
    wi3 = doc["work_items"][2]
    assert wi3["title"] == "Vault v2" and wi3["description"] == "Tokens, rotated." and wi3["phase"] == 1
    assert wi3["priority"] == "should" and wi3["estimate_days"] == 4 and wi3["depends_on"] == ["WI-001"]
    assert wi3["requirements"] == ["FR-RSK-01", "TR-01"]
    assert [ac["covers"] for ac in wi3["acceptance_criteria"]] == [["FR-RSK-01"], ["TR-01"]]
    # The board tickets are left out, with the reason and the dependency that was dropped.
    assert doc["excluded"] == [
        {"key": "S-1", "title": "Risk score", "reason": "its key is not a work item id (WI-NNN)", "needed_by": ["WI-003"]},
        {"key": "S-2", "title": "Fix the logo", "reason": "its key is not a work item id (WI-NNN)"},
    ]
    assert doc["requirements"]["FR-RSK-01"] == {"text": "Score a risk.", "kind": "functional", "priority": "must",
                                                "source": "Call", "origin": "board"}
    assert doc["requirements"]["FR-REG-04"]["origin"] == "file"
    reqs = export_requirements(db, pid)
    assert work_items_problems(_wire(reqs)) == [] and reqs["work_items"] == []
    assert reqs["requirements"] == doc["requirements"]


def test_a_work_item_that_would_not_import_is_left_out_instead_of_breaking_the_export():
    db, pid = _board_project()
    # An epic that no longer exists, written straight into the row.
    db.execute("UPDATE tickets SET epic = 'GONE' WHERE ticket_key = 'WI-001'")
    doc = export_backlog(db, pid)
    assert work_items_problems(_wire(doc)) == []
    assert [i["id"] for i in doc["work_items"]] == ["WI-002", "WI-003"]
    gone = [e for e in doc["excluded"] if e["key"] == "WI-001"][0]
    assert "unknown epic GONE" in gone["reason"] and gone["needed_by"] == ["WI-002", "WI-003"]
    assert all(i["depends_on"] == [] for i in doc["work_items"])


def test_the_board_backlog_round_trips_into_a_fresh_instance():
    a, pa = _board_project()
    exported = export_backlog(a, pa)
    b = memory_db()
    pb = _project(b, "Copy", "C")
    result = import_work_items(b, _wire(exported), pb)
    assert result["created"] == ["WI-001", "WI-002", "WI-003"]
    assert result["requirements"]["added"] == list(exported["requirements"])
    again = export_backlog(b, pb)
    assert _same(_without_export_meta(again), _without_export_meta(exported))
    meta_a, meta_b = work_item_meta(a, pa), work_item_meta(b, pb)
    assert (meta_a["project"], meta_a["version"]) == (meta_b["project"], meta_b["version"]) == ("Demo", "1.0")
    for key in ("conventions", "global_definition_of_done", "glossary", "overview"):
        assert json.loads(meta_a[key]) == json.loads(meta_b[key]), key
    # Imported into B, the requirements came from a file.
    assert "origin" not in requirement_catalogue(b, pb)["FR-RSK-01"]


# --- requirements-only import ------------------------------------------------------------------------------------

def test_a_requirements_only_document_is_valid_and_anything_else_without_work_items_is_not():
    assert work_items_problems({"requirements": {"FR-01": {"text": "x"}}}) == []
    assert work_items_problems({"requirements": {"FR-01": {"text": "x"}}, "work_items": []}) == []
    assert work_items_problems({"requirements": {}, "work_items": []}) == []
    assert work_items_problems({}) != []
    assert work_items_problems({"work_items": []}) != []
    assert work_items_problems({"requirements": {"bad id": {"text": "x"}}}) != []
    assert work_items_problems({"requirements": {"FR-01": {"text": "x"}}, "work_items": "no"}) != []


def test_export_requirements_then_import_into_a_project_with_its_own_board_requirements():
    a, pa = _board_project()
    exported = _wire(export_requirements(a, pa))

    b = memory_db()
    pb = _project(b, "Other", "O")
    # B: its own board requirement, a board requirement with an id the file defines, and one from an earlier file.
    add_requirement(b, pb, {"kind": "functional", "text": "B's own."})  # FR-01
    add_requirement(b, pb, {"id": "FR-RSK-01", "kind": "business", "text": "B's version."})
    import_work_items(b, {"requirements": {"DR-01": {"text": "From an earlier file.", "kind": "data"},
                                           "TR-01": {"text": "Every legacy action has a decision.", "kind": "transition",
                                                     "priority": "", "source": ""}}}, pb)
    tickets_before = b.execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"]
    meta_before = work_item_meta(b, pb)

    catalogue_before = requirement_catalogue(b, pb)
    preview = preview_import(b, exported, pb)
    assert requirement_catalogue(b, pb) == catalogue_before and "FR-REG-04" not in catalogue_before

    result = import_work_items(b, exported, pb)
    assert result["requirements_only"] is True and result["created"] == []
    assert result["requirements"] == preview["requirements"] == {
        "added": ["FR-REG-04", "NFR-SEC-01"], "updated": ["FR-RSK-01"], "unchanged": ["TR-01"], "removed": []}
    assert import_summary(result) == "Imported requirements: 2 added, 1 updated, 1 unchanged."
    after = requirement_catalogue(b, pb)
    assert after["FR-01"] == {"text": "B's own.", "kind": "functional", "priority": "", "source": "", "origin": "board"}
    assert after["FR-RSK-01"] == {"text": "Score a risk.", "kind": "functional", "priority": "must", "source": "Call"}  # file wins
    assert after["DR-01"]["text"] == "From an earlier file."  # a requirements-only import drops nothing
    assert list(after) == ["FR-01", "FR-RSK-01", "DR-01", "TR-01", "FR-REG-04", "NFR-SEC-01"]
    assert b.execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"] == tickets_before
    assert {k: v for k, v in work_item_meta(b, pb).items() if k != "requirements"} == \
        {k: v for k, v in meta_before.items() if k != "requirements"}

    again = import_work_items(b, exported, pb)
    assert again["requirements"]["added"] == [] and again["requirements"]["updated"] == []
    assert len(again["requirements"]["unchanged"]) == 4


def test_check_only_changes_nothing():
    a, pa = _board_project()
    exported = _wire(export_backlog(a, pa))
    b = memory_db()
    pb = _project(b, "Other", "O")
    preview = preview_import(b, exported, pb)
    assert preview["created"] == ["WI-001", "WI-002", "WI-003"] and len(preview["requirements"]["added"]) == 4
    assert b.execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"] == 0
    assert requirement_catalogue(b, pb) == {} and list_epics(b, pb) == {} and not b.in_transaction


def test_export_filenames():
    assert project_slug("Bookshelf App!") == "bookshelf-app" and project_slug("…") == "project"
    assert export_filename({"name": "Shop Front"}, "backlog", "2026-12-16T10:00:00+00:00") == "shop-front-backlog-20261216.json"


# --- the API -----------------------------------------------------------------------------------------------------

def _team(client, monkeypatch):
    admin = client
    ah = sign_in(admin)
    pid = make_project(admin, ah, name="Alpha Team", key_prefix="A")
    olive, alice, eve = new_client(client), new_client(client), new_client(client)
    oh = login_as(olive, monkeypatch, "olive", 21)
    alh = login_as(alice, monkeypatch, "alice", 22)
    eh = login_as(eve, monkeypatch, "eve", 23)
    join_and_approve(olive, oh, admin, ah, pid, role="owner")
    join_and_approve(alice, alh, admin, ah, pid)
    r = olive.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "It works."}, headers=oh)
    assert r.status_code == 201 and r.json()["id"] == "FR-01", r.text
    return pid, (olive, oh), (alice, alh), (eve, eh)


def _upload(c, h, pid, doc, check=False, **data):
    raw = json.dumps(doc).encode()
    return c.post(f"/api/projects/{pid}/import" + ("?check=1" if check else ""),
                  files={"work_items": ("w.json", raw, "application/json")}, data=data, headers=h)


def _catalogue(c, pid) -> dict:
    return {r["id"]: r["requirement"] for r in c.get(f"/api/projects/{pid}/requirements").json()["rows"]}


def test_export_endpoints_send_a_named_attachment_to_members_and_404_to_others(client, monkeypatch):
    pid, (olive, oh), (alice, _), (eve, _) = _team(client, monkeypatch)
    assert _upload(olive, oh, pid, sample_with_requirements()).status_code == 200
    day = re.compile(r"[0-9]{8}")
    for what in ("requirements", "backlog"):
        r = alice.get(f"/api/projects/{pid}/export/{what}")
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("application/json")
        disposition = r.headers["content-disposition"]
        m = re.fullmatch(r'attachment; filename="alpha-team-' + what + r'-([0-9]+)\.json"', disposition)
        assert m and day.fullmatch(m.group(1)), disposition
        doc = r.json()
        assert work_items_problems(doc) == []
        assert doc["exported_from"]["instance"] == "https://tickets.example.com"
        assert doc["exported_from"]["project"] == "Alpha Team" and doc["exported_from"]["exported_at"] != ""
        assert "FR-01" in doc["requirements"] and doc["requirements"]["FR-01"]["origin"] == "board"
        assert eve.get(f"/api/projects/{pid}/export/{what}").status_code == 404
        assert eve.get(f"/api/projects/999/export/{what}").status_code == 404
    backlog = alice.get(f"/api/projects/{pid}/export/backlog").json()
    assert [i["id"] for i in backlog["work_items"]] == ["WI-001", "WI-002", "WI-003"]


def test_a_members_requirements_only_import_is_a_proposal_the_owner_approves(client, monkeypatch):
    pid, (olive, oh), (alice, alh), _ = _team(client, monkeypatch)
    doc = {"project": "Elsewhere", "requirements": {
        "FR-01": {"text": "It works well.", "kind": "functional", "origin": "board"},
        "NFR-02": {"text": "Fast.", "kind": "non-functional"}}, "work_items": []}

    r = _upload(alice, alh, pid, doc, check=True)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["checked"] is True and body["requirements_only"] is True
    assert body["requirements"] == {"added": 1, "updated": 1, "unchanged": 0, "removed": 0}
    assert body["notice"] == "OK: requirements only. Requirements 1 added, 1 updated, 0 unchanged. Nothing imported."
    assert set(_catalogue(olive, pid)) == {"FR-01"}

    r = _upload(alice, alh, pid, doc, reason="Their catalogue.")
    assert r.status_code == 202, r.text
    proposal = r.json()["proposal"]
    assert proposal["kind"] == "import" and proposal["payload"]["summary"]["requirements_only"] is True
    assert proposal["payload"]["summary"]["requirements"] == 2
    assert _catalogue(olive, pid)["FR-01"]["text"] == "It works."

    r = olive.post(f"/api/proposals/{proposal['id']}/approve", json={}, headers=oh)
    assert r.status_code == 200, r.text
    applied = r.json()["proposal"]["result"]["import"]["requirements"]
    assert applied == {"added": ["NFR-02"], "updated": ["FR-01"], "unchanged": [], "removed": []}
    after = _catalogue(olive, pid)
    assert after["FR-01"]["text"] == "It works well." and after["NFR-02"]["kind"] == "non-functional"
    assert "origin" not in after["FR-01"]  # the file defines it now


def test_an_owners_import_reports_the_requirement_counts(client, monkeypatch):
    pid, (olive, oh), _, _ = _team(client, monkeypatch)
    r = _upload(olive, oh, pid, sample_with_requirements(), check=True)
    assert r.json()["requirements"] == {"added": 3, "updated": 0, "unchanged": 0, "removed": 0}
    assert "requirements 3 added, 0 updated, 0 unchanged" in r.json()["notice"]
    assert _catalogue(olive, pid).keys() == {"FR-01"}
    r = _upload(olive, oh, pid, sample_with_requirements())
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["requirements"]["added"] == ["FR-REG-04", "NFR-SEC-01", "TR-01"]
    assert "requirements 3 added, 0 updated, 0 unchanged" in r.json()["notice"]
    r = _upload(olive, oh, pid, {"requirements": {"FR-01": {"text": "It works."}}})
    assert r.json()["notice"] == "Imported requirements: 0 added, 1 updated, 0 unchanged."
