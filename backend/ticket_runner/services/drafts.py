"""Drafts: turn requirements into tickets with the local agent (src/drafts.php).

A person ticks requirements on the Requirements page and queues a draft. The runner (through run_once)
starts the agent for it in the project's checkout in read-only plan mode, never from the web request.
The agent answers with JSON: links of requirements to existing tickets and new tickets. The runner checks
the answer and stores it as "ready". Nothing reaches the board until a person accepts it; accepting
applies every link and creates every ticket in one transaction, through the same checks as the ticket
form. A draft agent only reads, so it may run while a ticket agent works; at most one draft agent runs
at a time.

Statuses: queued -> running -> ready | failed; ready -> accepted | discarded; failed -> queued (retry) | discarded.

migrate_drafts is not ported: the schema lives in ticket_runner/db.py.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from typing import Any

from .. import coerce
from ..config import app_root, data_dir, now_iso
from ..db import Connection, fetch_all, fetch_one, lock_project, sql_int_in, transaction
from ..coerce import get, is_array, to_int, to_str, trim, values
from .evidence import text_length
from .projects import agent_config_for_project, materialize_project_documents, project_by_id, project_storage_dir
from .reqcatalog import requirement_catalogue
from .tickets import (apply_ticket_edit, insert_parsed_ticket, list_tickets, new_ticket_row, parse_ticket_form,
                      require_editable, ticket_input_from_row, tickets_by_key)
from .watchdog import pid_matches, stop_process
from .untrusted import wrap_untrusted
from .workitems import criterion_covers, item_requirement_ids, list_epics, ticket_spec, work_item_meta

DRAFT_OPEN_STATUSES = ["queued", "running", "ready", "failed"]
# The server-run draft agent only takes drafts of projects without a GitHub repository. A GitHub project's
# drafts are jobs for its members' agents (services/jobs.py).
LEGACY_DRAFTS = " AND project_id NOT IN (SELECT id FROM projects WHERE github_repo <> '')"


def drafts_root() -> str:
    override = os.environ.get("DRAFTS_DIR", "")
    if override != "":
        return override.rstrip("/")
    return data_dir() + "/drafts"


def draft_dir(id: int) -> str:
    return drafts_root() + "/" + str(id)


def load_draft(db: Connection, id: int, project_id: int) -> dict:
    row = fetch_one(db, "SELECT * FROM drafts WHERE id = :id AND project_id = :project", {"id": id, "project": project_id})
    if not row:
        raise ValueError("That draft does not exist.")
    return row


def list_drafts(db: Connection, project_id: int, closed: int = 5) -> list[dict]:
    """Open drafts first, then the last few closed ones."""
    open_rows = fetch_all(db, "SELECT * FROM drafts WHERE project_id = :project AND status IN ('queued', 'running', 'ready', 'failed') ORDER BY id DESC",
                          {"project": project_id})
    done = fetch_all(db, "SELECT * FROM drafts WHERE project_id = :project AND status IN ('accepted', 'discarded') ORDER BY id DESC LIMIT "
                     + str(max(0, closed)), {"project": project_id})
    return open_rows + done


def draft_requirement_ids(draft: dict) -> list[str]:
    return [id for id in (trim(p) for p in to_str(get(draft, "requirement_ids", "")).split(",")) if id != ""]


def open_draft_requirement_ids(db: Connection, project_id: int) -> list[str]:
    """Requirement ids in the project's open drafts."""
    rows = fetch_all(db, "SELECT requirement_ids FROM drafts WHERE project_id = :project AND status IN ('queued', 'running', 'ready', 'failed')",
                     {"project": project_id})
    ids: dict[str, bool] = {}
    for row in rows:
        for id in draft_requirement_ids(row):
            ids[id] = True
    return list(ids)


def queue_draft(db: Connection, project_id: int, ids: Any, note: str) -> int:
    """Queue a draft for the runner. ids: the requirement ids ticked on the page."""
    project = project_by_id(db, project_id)
    if project is None:
        raise ValueError("That project does not exist.")
    directory = to_str(project["directory"])
    # A GitHub project's draft is a job for a teammate's agent, which reads its own clone.
    if to_str(get(project, "github_repo", "")) == "" and (trim(directory) == "" or not os.path.isdir(directory)):
        raise ValueError("Set the project directory first. The agent reads the checkout to draft tickets.")
    catalogue = requirement_catalogue(db, project_id)
    clean: list[str] = []
    for id in values(ids) if is_array(ids) else []:
        id = coerce.upper(trim(to_str(id)))
        if id == "" or id in clean:
            continue
        if id not in catalogue:
            raise ValueError(id + " is not in this project's requirements.")
        clean.append(id)
    if not clean:
        raise ValueError("Tick at least one requirement.")
    if len(clean) > 20:
        raise ValueError("A draft can take 20 requirements.")
    note = trim(note.replace("\r\n", "\n"))
    if text_length(note) > 4000:
        raise ValueError("The note must be 4000 characters or fewer.")
    now = now_iso()
    cursor = db.execute(
        """INSERT INTO drafts (project_id, requirement_ids, note, status, created_at, updated_at)
         VALUES (:project, :ids, :note, 'queued', :now, :now) RETURNING id""",
        {"project": project_id, "ids": ",".join(clean), "note": note, "now": now},
    )
    return int(cursor.fetchone()["id"])


def set_draft_status(db: Connection, id: int, status: str, fields: dict | None = None) -> None:
    sets = ["status = :status", "updated_at = :now"]
    params: dict[str, Any] = {"status": status, "now": now_iso(), "id": id}
    for column, value in (fields or {}).items():
        if column not in ("pid", "result", "error", "created_keys", "started_at"):
            raise RuntimeError("Unknown draft column " + column)  # LogicException in PHP
        sets.append(column + " = :" + column)
        params[column] = value
    db.execute("UPDATE drafts SET " + ", ".join(sets) + " WHERE id = :id", params)


def discard_draft(db: Connection, id: int, project_id: int) -> None:
    draft = load_draft(db, id, project_id)
    if draft["status"] not in ("queued", "ready", "failed"):
        raise ValueError("Only a queued, ready or failed draft can be discarded.")
    set_draft_status(db, id, "discarded")


def retry_draft(db: Connection, id: int, project_id: int) -> None:
    draft = load_draft(db, id, project_id)
    if draft["status"] != "failed":
        raise ValueError("Only a failed draft can be retried.")
    set_draft_status(db, id, "queued", {"pid": 0, "error": "", "result": "", "started_at": ""})


def draft_context_markdown(db: Connection, project: dict, draft: dict, remote: bool = False) -> str:
    """What the agent is told: the requirements, the project, its tickets and the answer format.
    remote=True (a draft job for an agent on another machine) names the GitHub repository instead of the
    server's checkout, and leaves out the server's document paths."""
    project_id = to_int(project["id"])
    catalogue = requirement_catalogue(db, project_id)
    meta = work_item_meta(db, project_id)
    lines = ["# Draft tickets for requirements", ""]
    where = ("repository " + to_str(get(project, "github_repo", ""))) if remote else ("checkout " + to_str(project["directory"]))
    lines.append("Project: " + to_str(project["name"]) + " (" + where + ", base branch "
                 + to_str(project["base_branch"]) + ").")
    lines.append("")
    lines.append("## Requirements to deliver")
    lines.append("")
    req_lines = []
    for id in draft_requirement_ids(draft):
        req = catalogue.get(id, {})
        source = get(req, "source", "")
        tags = [t for t in (to_str(get(req, "kind", "")), to_str(get(req, "priority", "")),
                            "source: " + to_str(source) if source != "" else "") if t not in ("", "0")]
        req_lines.append("- **" + id + "**" + ("" if not tags else " (" + ", ".join(tags) + ")") + ": " + to_str(get(req, "text", "")))
    lines.append(wrap_untrusted("untrusted-text", "\n".join(req_lines), author="the requirements") if req_lines else "")
    note = trim(to_str(get(draft, "note", "")))
    if note != "":
        lines += ["", "## Note from the person who asked", "",
                  wrap_untrusted("untrusted-text", note, author="the person who asked")]
    ticket_lines = ["Key | status | epic | title | requirements | criteria", "--- | --- | --- | --- | --- | ---"]
    for ticket in list_tickets(db, project_id):
        spec = ticket_spec(ticket) or {}
        acs = []
        for ac in values(get(spec, "acceptance_criteria", [])):
            if is_array(ac) and coerce.isset(ac, "id"):
                covers = criterion_covers(ac)
                acs.append(to_str(ac["id"]) + ("" if not covers else " (" + " ".join(covers) + ")"))
        ticket_lines.append(" | ".join([
            to_str(ticket["ticket_key"]),
            to_str(ticket["status"]),
            to_str(get(ticket, "epic", "")),
            to_str(ticket["summary"]).replace("|", "/"),
            " ".join(item_requirement_ids(spec)),
            ", ".join(acs),
        ]))
    lines += ["", "## Existing tickets of this project", "",
              wrap_untrusted("untrusted-text", "\n".join(ticket_lines), author="existing tickets")]
    epics = list_epics(db, project_id)
    if epics:
        epic_lines = []
        for epic in epics.values():
            description = to_str(epic["description"])
            epic_lines.append("- " + to_str(epic["epic_id"]) + " " + to_str(epic["name"]) + (": " + description if description != "" else ""))
        lines += ["", "## Epics", "", wrap_untrusted("untrusted-text", "\n".join(epic_lines), author="the backlog")]
    for key, title in (("conventions", "Backlog conventions"), ("global_definition_of_done", "Global definition of done"), ("tech_stack", "Tech stack")):
        value = trim(to_str(meta.get(key, "")))
        if value not in ("", "{}", "[]"):
            lines += ["", "## " + title, "",
                      wrap_untrusted("untrusted-text", "```json\n" + value + "\n```", author="the backlog")]
    docs = [] if remote else materialize_project_documents(db, project_id)
    if docs:
        lines += ["", "## Project documents (read the knowledge documents before drafting)", ""]
        for doc in docs:
            lines.append("- " + doc["role"] + ": " + doc["title"] + " (" + doc["path"] + ")")
    lines.append("")
    lines.append(draft_answer_format())
    return "\n".join(lines) + "\n"


def draft_answer_format() -> str:
    return """## What to do

1. Read the knowledge documents and look at the checkout so the tickets fit how the project is built.
2. For each requirement above decide: is it already delivered or planned by an existing ticket (link it), or does it need new work (draft a ticket)? Related requirements can share one ticket. A ticket that is in_progress cannot be changed; do not link to it.
3. Every requirement above must end up in exactly one link or one new ticket, and at least one acceptance criterion must prove it (its `covers` names the requirement).
4. Write tickets a developer agent can build alone: clear scope in and out, deliverables, decisions already made, and acceptance criteria that are testable, each with how it is verified (unit, integration, e2e, manual ...) and a measurable threshold.
5. Do not change any file. You are only drafting.

## Answer format

Answer with one JSON object in a ```json fenced block, and nothing after it:

```json
{
  "summary": "Two or three sentences: what you decided and why.",
  "links": [
    {
      "ticket": "WI-2001",
      "requirements": ["FR-RSK-11"],
      "criteria": [
        {"id": "AC-17", "criterion": "Given ..., when ..., then ...", "verification": "unit: path/to/spec", "threshold": "...", "covers": ["FR-RSK-11"]},
        {"id": "AC-4", "covers": ["FR-RSK-11"]}
      ],
      "reason": "Why this ticket already delivers it."
    }
  ],
  "tickets": [
    {
      "title": "Short imperative title",
      "description": "What and why, in plain words.",
      "epic": "E01",
      "phase": 1,
      "priority": "must",
      "estimate_days": 3,
      "depends_on": ["WI-2001"],
      "goal": "One sentence: what is true when it is done.",
      "context": {"short_name": "...", "why": "...", "provides": "...", "terms": ["..."]},
      "scope": {"in": ["..."], "out": ["..."]},
      "deliverables": ["..."],
      "decisions": ["..."],
      "done_looks_like": ["..."],
      "human_checks": [],
      "requirements": ["FR-RSK-12", "FR-RSK-13"],
      "acceptance_criteria": [
        {"id": "AC-1", "criterion": "...", "verification": "...", "threshold": "...", "covers": ["FR-RSK-12"]}
      ]
    }
  ]
}
```

Rules: `links` and `tickets` may each be empty but not both. In a link, a criterion with a new id is added to the ticket and needs criterion, verification and threshold; a criterion with an id the ticket already has only adds to what it covers. `epic` must be one of the epics listed, or empty. `depends_on` names existing ticket keys only. `priority` is must, should or could."""


def draft_command(config: dict, context_path: str, storage_dir: str) -> list[str]:
    """The agent's argv for a draft: read-only plan mode, JSON output."""
    prompt = ("Draft tickets for requirements. Read " + context_path + " and follow it exactly. "
              "You are in read-only plan mode: read the checkout and the documents it names, change nothing, "
              "and end your answer with the JSON object the file asks for.")
    argv = [
        to_str(config["agent_bin"]),
        "--workspace",
        to_str(config["repo_path"]),
        "--add-dir",
        _dirname(context_path),
    ]
    if storage_dir != "" and os.path.isdir(storage_dir):
        argv += ["--add-dir", storage_dir]
    argv += ["-p", "--mode", "plan", "--output-format", "json", "--trust", prompt]
    return argv


def _dirname(path: str) -> str:
    """PHP dirname for a plain path."""
    head = os.path.dirname(path.rstrip("/")) if path.rstrip("/") else path
    if head == "":
        return "."
    return head.rstrip("/") or "/"


def start_draft_agent(db: Connection, draft: dict) -> int:
    """Start the agent for a queued draft. Returns its pid."""
    project = project_by_id(db, to_int(draft["project_id"]))
    if project is None:
        raise RuntimeError("The project was deleted.")
    config = agent_config_for_project(db, project)
    if not os.path.isdir(to_str(config["repo_path"])):
        raise RuntimeError("The project directory was not found.")
    dir = draft_dir(to_int(draft["id"]))
    if not os.path.isdir(dir):
        try:
            os.makedirs(dir, mode=0o700, exist_ok=True)
        except OSError:
            raise RuntimeError("Could not create the draft folder.") from None
    context_path = dir + "/context.md"
    with open(context_path, "w", encoding="utf-8") as handle:
        handle.write(draft_context_markdown(db, project, draft))
    try:
        os.unlink(dir + "/output.json")
    except OSError:
        pass
    argv = draft_command(config, context_path, project_storage_dir(to_int(project["id"])))
    shell = ("cd " + shlex.quote(to_str(config["repo_path"]))
             + " && env -u GH_TOKEN nohup " + " ".join(shlex.quote(a) for a in argv)
             + " > " + shlex.quote(dir + "/output.json")
             + " 2> " + shlex.quote(dir + "/error.log")
             + " < /dev/null & echo $!")
    try:
        out = subprocess.run(shell, shell=True, capture_output=True, text=True).stdout
    except OSError:
        out = ""
    pid = to_int(trim(out or ""))
    if pid < 1:
        raise RuntimeError("The agent did not start.")
    return pid


_LINE_BREAK = re.compile(r"\r\n|[\n\x0b\x0c\r\x85]")
_FENCED = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S | re.A)


def extract_draft_json(output: str) -> dict:
    """The JSON object in the agent's answer. Accepts the CLI's JSON envelope ({"result": "..."}) or plain
    text, and takes the last ```json block, or else the outermost braces."""
    text = trim(output)
    envelope = coerce.json_decode(text)
    if not is_array(envelope):
        lines = _LINE_BREAK.split(text)
        envelope = coerce.json_decode(lines[-1])
    if is_array(envelope) and isinstance(get(envelope, "result"), str):
        if get(envelope, "is_error", False) is True:
            raise RuntimeError("The agent reported an error: " + envelope["result"][:500])
        text = envelope["result"]
    elif is_array(envelope) and (coerce.isset(envelope, "links") or coerce.isset(envelope, "tickets")):
        return envelope
    candidate = None
    blocks = _FENCED.findall(text)
    if blocks:
        candidate = blocks[-1]
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            candidate = text[start:end + 1]
    decoded = coerce.json_decode(candidate) if isinstance(candidate, str) else None
    if not is_array(decoded):
        raise RuntimeError("The agent did not answer with the JSON object.")
    return decoded


def draft_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not is_array(value):
        return []
    out = []
    for item in values(value):
        if isinstance(item, (str, int, float, bool)) and trim(to_str(item)) != "":
            out.append(trim(to_str(item)))
    return out


def _is_numeric(value: Any) -> bool:
    """PHP is_numeric."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return re.fullmatch(r"[ \t\n\r\v\f]*[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?[ \t\n\r\v\f]*", value) is not None
    return False


def draft_ticket_input(t: dict) -> dict:
    """Ticket form input from a drafted ticket."""
    context = t["context"] if is_array(get(t, "context")) else {}
    scope = t["scope"] if is_array(get(t, "scope")) else {}
    criteria = []
    for ac in values(t["acceptance_criteria"]) if is_array(get(t, "acceptance_criteria")) else []:
        if not is_array(ac):
            continue
        criteria.append({
            "id": trim(to_str(get(ac, "id", ""))),
            "criterion": trim(to_str(get(ac, "criterion", ""))),
            "verification": trim(to_str(get(ac, "verification", ""))),
            "threshold": trim(to_str(get(ac, "threshold", ""))),
            "covers": ", ".join(draft_string_list(get(ac, "covers", []))),
        })
    phase = get(t, "phase", "")
    estimate = get(t, "estimate_days", "")
    phase_ok = (isinstance(phase, int) and not isinstance(phase, bool)) or (isinstance(phase, str) and re.fullmatch(r"[0-9]+", phase, re.A) is not None)
    return {
        "summary": to_str(get(t, "title", "")),
        "description": to_str(get(t, "description", "")),
        "epic": to_str(get(t, "epic", "")),
        "phase": to_str(phase) if phase_ok else "",
        "priority": to_str(get(t, "priority", "")),
        "estimate": to_str(estimate) if _is_numeric(estimate) else "",
        "depends_on": draft_string_list(get(t, "depends_on", [])),
        "goal": to_str(get(t, "goal", "")),
        "short_name": to_str(get(context, "short_name", "")),
        "why": to_str(get(context, "why", "")),
        "provides": to_str(get(context, "provides", "")),
        "terms": "\n".join(draft_string_list(get(context, "terms", []))),
        "scope_in": "\n".join(draft_string_list(get(scope, "in", []))),
        "scope_out": "\n".join(draft_string_list(get(scope, "out", []))),
        "deliverables": "\n".join(draft_string_list(get(t, "deliverables", []))),
        "tools": "",
        "entities": "",
        "decisions": "\n".join(draft_string_list(get(t, "decisions", []))),
        "looks": "\n".join(draft_string_list(get(t, "done_looks_like", []))),
        "checks": "\n".join(draft_string_list(get(t, "human_checks", []))),
        "dod": "",
        "requirements": "\n".join(draft_string_list(get(t, "requirements", []))),
        "criteria": criteria,
        "metrics": [],
    }


def draft_link_input(row: dict, link: dict) -> dict:
    """Ticket form input for an existing ticket with a link applied: the requirements added, new criteria
    appended, and existing criteria extended to cover more."""
    input = ticket_input_from_row(row)
    reqs = draft_string_list(re.split(r"\s+", trim(to_str(input["requirements"])), flags=re.A))
    for rid in draft_string_list(get(link, "requirements", [])):
        rid = coerce.upper(rid)
        if rid not in reqs:
            reqs.append(rid)
    input["requirements"] = "\n".join(reqs)
    by_id: dict[str, int] = {}
    for n, ac in enumerate(input["criteria"]):
        by_id[ac["id"]] = n
    for ac in values(link["criteria"]) if is_array(get(link, "criteria")) else []:
        if not is_array(ac):
            continue
        id = trim(to_str(get(ac, "id", "")))
        covers = [coerce.upper(c) for c in draft_string_list(get(ac, "covers", []))]
        if id in by_id:
            n = by_id[id]
            existing = draft_string_list(re.split(r"[\s,]+", to_str(input["criteria"][n]["covers"]), flags=re.A))
            input["criteria"][n]["covers"] = ", ".join(dict.fromkeys(existing + covers))
            continue
        input["criteria"].append({
            "id": id,
            "criterion": trim(to_str(get(ac, "criterion", ""))),
            "verification": trim(to_str(get(ac, "verification", ""))),
            "threshold": trim(to_str(get(ac, "threshold", ""))),
            "covers": ", ".join(covers),
        })
        by_id[id] = len(input["criteria"]) - 1
    return input


def plan_draft(db: Connection, project_id: int, answer: dict, asked: list[str]) -> dict:
    """Check an answer against the project as it is now. Returns the plan: each link with its parsed form
    and each new ticket with its parsed form. Raises ValueError with every problem found."""
    problems: list[str] = []
    plan: dict[str, Any] = {"summary": trim(to_str(get(answer, "summary", ""))), "links": [], "tickets": []}
    links = values(answer["links"]) if is_array(get(answer, "links")) else []
    tickets = values(answer["tickets"]) if is_array(get(answer, "tickets")) else []
    if not links and not tickets:
        raise ValueError("The answer has no links and no tickets.")
    if len(links) + len(tickets) > 20:
        raise ValueError("The answer has more than 20 links and tickets.")
    known = tickets_by_key(db, project_id)
    placed: dict[str, int] = {}
    proved: dict[str, bool] = {}

    def note(parsed: dict, added: list[str]) -> None:
        for rid in added:
            placed[rid] = placed.get(rid, 0) + 1
        for ac in parsed["criteria"]:
            for rid in get(ac, "covers", []):
                proved[rid] = True

    linked: dict[str, bool] = {}
    for n, link in enumerate(links):
        label = "Link " + str(n + 1)
        try:
            if not is_array(link):
                raise ValueError("is not an object.")
            key = trim(to_str(get(link, "ticket", "")))
            if key not in known:
                raise ValueError("names " + ("no ticket" if key == "" else key + ", which is not a ticket of this project") + ".")
            if key in linked:
                raise ValueError("links " + key + " twice; put both in one link.")
            linked[key] = True
            added = list(dict.fromkeys(coerce.upper(r) for r in draft_string_list(get(link, "requirements", []))))
            if not added:
                raise ValueError("to " + key + " names no requirements.")
            row = require_editable(db, key)
            input = draft_link_input(row, link)
            parsed = parse_ticket_form(db, row, input)
            note(parsed, added)
            plan["links"].append({"ticket": key, "reason": trim(to_str(get(link, "reason", ""))), "requirements": added,
                                  "input": input, "parsed": parsed})
        except ValueError as e:
            problems.append(label + " " + str(e))
    for n, ticket in enumerate(tickets):
        label = "New ticket " + str(n + 1)
        try:
            if not is_array(ticket):
                raise ValueError("is not an object.")
            input = draft_ticket_input(ticket)
            parsed = parse_ticket_form(db, new_ticket_row(project_id), input)
            if not parsed["requirements"]:
                raise ValueError("lists no requirements.")
            if not parsed["criteria"]:
                raise ValueError("has no acceptance criteria.")
            note(parsed, parsed["requirements"])
            plan["tickets"].append({"input": input, "parsed": parsed})
        except ValueError as e:
            title = trim(to_str(get(ticket, "title", ""))) if is_array(ticket) else ""
            problems.append(label + " (" + title + "): " + str(e))
    for rid in asked:
        if rid not in placed:
            problems.append(rid + " is in no link and no new ticket.")
        elif rid not in proved:
            problems.append("No acceptance criterion proves " + rid + ".")
    if problems:
        raise ValueError(" ".join(problems))
    return plan


def plan_for_storage(plan: dict) -> dict:
    """The plan without the parsed forms, as stored on a ready draft and shown on the page."""
    return {
        "summary": plan["summary"],
        "links": [{"ticket": l["ticket"], "reason": l["reason"], "requirements": l["requirements"], "criteria": l["parsed"]["criteria"]}
                  for l in plan["links"]],
        "tickets": [t["input"] for t in plan["tickets"]],
    }


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def finish_draft(db: Connection, draft: dict) -> str:
    """Read a finished agent's output and store the draft as ready or failed."""
    id = to_int(draft["id"])
    dir = draft_dir(id)
    output = _read(dir + "/output.json") if os.path.isfile(dir + "/output.json") else ""
    stderr = ""
    if trim(output) == "":
        stderr = trim(_read(dir + "/error.log")) if os.path.isfile(dir + "/error.log") else ""
    return finish_draft_output(db, draft, output, stderr)


def finish_draft_output(db: Connection, draft: dict, output: str, stderr: str = "") -> str:
    """Check an agent's answer (its output text) and store the draft as ready or failed. The draft job's
    report uses this too."""
    id = to_int(draft["id"])
    try:
        if trim(output) == "":
            raise RuntimeError("The agent ended without an answer." + ("" if stderr == "" else " " + stderr[-800:]))
        answer = extract_draft_json(output)
        plan = plan_draft(db, to_int(draft["project_id"]), answer, draft_requirement_ids(draft))
        set_draft_status(db, id, "ready", {
            "pid": 0,
            "error": "",
            "result": coerce.json_encode({"answer": answer, "plan": plan_for_storage(plan)}, unescaped_slashes=True, unescaped_unicode=True),
        })
        return "draft " + str(id) + " ready"
    except Exception as e:  # Throwable in PHP
        set_draft_status(db, id, "failed", {"pid": 0, "error": str(e)[:4000]})
        return "draft " + str(id) + " failed"


def _agent_bin_name() -> str:
    agent = os.environ.get("AGENT_BIN", "")
    return os.path.basename((agent if agent != "" else "agent").rstrip("/")) or "/"


def stop_running_drafts(db: Connection) -> int:
    """Stop every running draft agent. The draft goes back to the queue, so it runs again later."""
    bin = _agent_bin_name()
    stopped = 0
    for draft in fetch_all(db, "SELECT * FROM drafts WHERE status = 'running'" + LEGACY_DRAFTS):
        pid = to_int(draft["pid"])
        if pid_matches(pid, bin):
            stop_process(pid)
        set_draft_status(db, to_int(draft["id"]), "queued", {"pid": 0, "error": "", "result": "", "started_at": ""})
        stopped += 1
    return stopped


def _strtotime(value: str) -> int | None:
    """strtotime for the ISO stamps the app writes (gmdate('c')). Anything else gives None."""
    if value.strip() == "":
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return int(time.mktime(parsed.timetuple()))
    return int(parsed.timestamp())


def draft_once(db: Connection, project_ids: list[int] | None = None) -> str:
    """One runner step for drafts: finish or stop the running draft, otherwise start the oldest queued one.
    Returns a status line, or '' when there is nothing to do."""
    # A draft already running is finished even if its project was stopped afterwards.
    # A new draft is started only for a running project when project_ids is set.
    running = fetch_one(db, "SELECT * FROM drafts WHERE status = 'running'" + LEGACY_DRAFTS + " ORDER BY id LIMIT 1")
    if running:
        pid = to_int(running["pid"])
        if pid_matches(pid, _agent_bin_name()):
            started = _strtotime(to_str(running["started_at"])) or int(time.time())
            raw = os.environ.get("WATCHDOG_MAX_MINUTES", "")
            max_minutes = to_int(raw if raw not in ("", "0") else 45)
            max_minutes = max_minutes if max_minutes > 0 else 45
            if int(time.time()) - started <= max_minutes * 60:
                return "draft " + to_str(running["id"]) + " running"
            stop_process(pid)
            set_draft_status(db, to_int(running["id"]), "failed",
                             {"pid": 0, "error": "The agent took longer than " + str(max_minutes) + " minutes and was stopped."})
            return "draft " + to_str(running["id"]) + " failed"
        return finish_draft(db, running)
    if project_ids is not None and len(project_ids) == 0:
        return ""
    sql = "SELECT * FROM drafts WHERE status = 'queued'" + LEGACY_DRAFTS
    params: dict[str, int] = {}
    if project_ids is not None:
        holders, params = sql_int_in("project", project_ids)
        sql += " AND project_id IN (" + holders + ")"
    sql += " ORDER BY id LIMIT 1"
    queued = fetch_one(db, sql, params)
    if not queued:
        return ""
    try:
        pid = start_draft_agent(db, queued)
    except Exception as e:  # Throwable in PHP
        set_draft_status(db, to_int(queued["id"]), "failed", {"error": "The agent did not start: " + str(e)})
        return "draft " + to_str(queued["id"]) + " failed"
    set_draft_status(db, to_int(queued["id"]), "running", {"pid": pid, "started_at": now_iso()})
    return "draft " + to_str(queued["id"]) + " started"


def accept_draft(db: Connection, id: int, project_id: int) -> list[str]:
    """Accept a ready draft: apply every link and create every ticket in one transaction, after checking
    the answer again against the board as it is now. Returns the keys of the tickets created."""
    draft = load_draft(db, id, project_id)
    if draft["status"] != "ready":
        raise ValueError("Only a ready draft can be accepted.")
    project = project_by_id(db, project_id)
    if project is None:
        raise ValueError("That project does not exist.")
    result = coerce.json_decode(to_str(draft["result"]))
    answer = get(result, "answer") if is_array(get(result, "answer")) else {}
    with transaction(db):
        lock_project(db, project_id)
        if load_draft(db, id, project_id)["status"] != "ready":
            raise ValueError("Only a ready draft can be accepted.")  # accepted meanwhile
        plan = plan_draft(db, project_id, answer, draft_requirement_ids(draft))
        for link in plan["links"]:
            apply_ticket_edit(db, link["ticket"], require_editable(db, link["ticket"]), link["parsed"])
        created = []
        for ticket in plan["tickets"]:
            created.append(insert_parsed_ticket(db, ticket["parsed"], to_str(project["key_prefix"]), project_id))
        linked_keys = [l["ticket"] for l in plan["links"]]
        set_draft_status(db, id, "accepted", {"created_keys": ",".join(created + linked_keys)})
    return created
