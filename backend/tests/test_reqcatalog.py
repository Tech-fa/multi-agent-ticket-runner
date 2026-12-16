"""tests/run.php tests whose subject is src/reqcatalog.php."""

from __future__ import annotations

import json
import os

from _core_fixtures import project_storage, raises_value_error, sample_with_requirements  # noqa: F401

from ticket_runner.db import memory_db
from ticket_runner.services.drafts import queue_draft
from ticket_runner.services.projects import create_project
from ticket_runner.services.reqcatalog import add_requirement, delete_requirement, requirement_catalogue, update_requirement
from ticket_runner.services.workitems import import_work_items


def draft_fixture(tmp_path):
    """A project with the sample backlog and requirements (tests/run.php draft_fixture)."""
    (tmp_path / "repo").mkdir()
    db = memory_db()
    id = int(create_project(db, "Shop", os.path.realpath(tmp_path / "repo"), "main", "", "S")["id"])
    import_work_items(db, sample_with_requirements(), id)
    return db, id


def test_requirement_catalogue_add_with_a_generated_or_typed_id_edit_and_delete_only_when_unused(tmp_path, monkeypatch):
    monkeypatch.setenv("DRAFTS_DIR", str(tmp_path / "drafts"))
    db, id = draft_fixture(tmp_path)
    first = add_requirement(db, id, {"kind": "functional", "area": "rsk", "text": "Score a risk.", "priority": "must"})
    second = add_requirement(db, id, {"kind": "functional", "area": "RSK", "text": "Review a risk."})
    nfr = add_requirement(db, id, {"kind": "non-functional", "text": "Fast."})
    assert [first, second, nfr] == ["FR-RSK-01", "FR-RSK-02", "NFR-01"], "generated ids: " + " ".join([first, second, nfr])
    assert add_requirement(db, id, {"id": "con-law-03", "kind": "constraint", "text": "Ontario OHSA."}) == "CON-LAW-03", "typed id not upper-cased"
    catalogue = requirement_catalogue(db, id)
    assert catalogue["FR-RSK-01"]["kind"] == "functional" and catalogue["FR-RSK-01"]["priority"] == "must" \
        and catalogue["FR-RSK-01"]["origin"] == "board", "fields not stored"
    for bad in (
        {"id": "FR-REG-04", "kind": "functional", "text": "dup"},
        {"kind": "wish", "text": "x"},
        {"kind": "functional", "text": ""},
        {"id": "bad id", "kind": "functional", "text": "x"},
        {"kind": "functional", "text": "x", "priority": "urgent"},
    ):
        assert raises_value_error(add_requirement, db, id, bad) is not None, "bad requirement accepted: " + json.dumps(bad)
    update_requirement(db, id, "FR-RSK-01", {"kind": "business", "text": "Score every risk.", "priority": "should", "source": "Client call"})
    req = requirement_catalogue(db, id)["FR-RSK-01"]
    assert req["kind"] == "business" and req["text"] == "Score every risk." and req["source"] == "Client call" \
        and req["origin"] == "board", "edit not stored"
    update_requirement(db, id, "NFR-SEC-01", {"kind": "non-functional", "text": "Argon2id."})
    message = raises_value_error(delete_requirement, db, id, "FR-REG-04")
    assert message is not None, "deleted a requirement a ticket delivers"
    assert "WI-001" in message, "refusal does not name the ticket"
    delete_requirement(db, id, "NFR-01")
    assert "NFR-01" not in requirement_catalogue(db, id), "delete did nothing"
    queue_draft(db, id, ["FR-RSK-02"], "")
    assert raises_value_error(delete_requirement, db, id, "FR-RSK-02") is not None, "deleted a requirement in an open draft"
    import_work_items(db, sample_with_requirements(), id)
    after = requirement_catalogue(db, id)
    assert "FR-RSK-01" in after and "CON-LAW-03" in after and "FR-REG-04" in after, "re-import dropped board requirements"
    assert after["NFR-SEC-01"]["text"] == "Passwords are hashed with argon2id.", "the file did not win for its own requirement"
