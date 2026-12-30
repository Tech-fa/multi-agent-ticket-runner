"""Projects (src/projects.php).

A project is one checkout and one board. Its skills and knowledge hub are stored here and written out as
files the agent reads. They are not the fixed docs in ticket-runner/docs. The schema (migrate_projects,
rebuild_scoped_table, ensure_project_column) is in ticket_runner/db.py.
"""

from __future__ import annotations

import glob
import os
import re
from typing import Any

from ..config import app_root, data_dir, cli_command, now_iso
from ..db import Connection, fetch_all, fetch_one, fetch_value, sql_int_in
from ..coerce import get, to_int, to_str, trim
from .evidence import text_length


def adopt_existing_board(db: Connection) -> None:
    """The first time the app opens a board that already has tickets, that board becomes a project."""
    from .workitems import project_skill_path

    projects = to_int(fetch_value(db, "SELECT COUNT(*) FROM projects"))
    tickets = to_int(fetch_value(db, "SELECT COUNT(*) FROM tickets WHERE project_id = 0"))
    if projects > 0 or tickets < 1:
        return
    directory = os.environ.get("REPO_PATH", "")
    directory = directory if directory != "" and os.path.isdir(directory) else ""
    branch = os.environ.get("BASE_BRANCH", "") or "main"
    prefix = os.environ.get("TICKET_PREFIX", "") or "T"
    skill = project_skill_path()
    name = os.path.basename(directory.rstrip("/")) if directory != "" else "Project"
    project = create_project(db, name, directory, branch, skill, prefix, True)
    id = to_int(project["id"])
    db.execute("UPDATE tickets SET project_id = :id WHERE project_id = 0", {"id": id})
    db.execute("UPDATE epics SET project_id = :id WHERE project_id = 0", {"id": id})
    db.execute("UPDATE work_item_meta SET project_id = :id WHERE project_id = 0", {"id": id})


def list_projects(db: Connection) -> list[dict]:
    return fetch_all(db, "SELECT * FROM projects ORDER BY lower(name) ASC, id ASC")


def project_by_id(db: Connection, id: int) -> dict | None:
    return fetch_one(db, "SELECT * FROM projects WHERE id = :id", {"id": id})


def project_runner_state(project: dict) -> int:
    return to_int(get(project, "runner_on", 0))


def project_runner_on(project: dict) -> bool:
    return project_runner_state(project) == 1


def project_runner_stopping(project: dict) -> bool:
    return project_runner_state(project) == 2


# Projects linked to a GitHub repository. Their tickets are jobs for agents on people's machines
# (services/jobs.py); the server never starts an agent, watches a process or reviews for them.
REPO_PROJECTS_SQL = "(SELECT id FROM projects WHERE github_repo <> '')"


def legacy_project_ids(db: Connection, project_ids: list[int] | None = None) -> list[int]:
    """The projects (of project_ids, or all) that the server still runs itself: no GitHub repository."""
    ids = [int(r["id"]) for r in fetch_all(db, "SELECT id FROM projects WHERE github_repo = '' ORDER BY id ASC")]
    return ids if project_ids is None else [i for i in ids if i in set(int(p) for p in project_ids)]


def running_project_ids(db: Connection) -> list[int]:
    return project_ids_in_states(db, [1])


def active_project_ids(db: Connection) -> list[int]:
    """Projects that are running or waiting for an in-progress ticket to finish."""
    return project_ids_in_states(db, [1, 2])


def project_ids_in_states(db: Connection, states: list[int]) -> list[int]:
    if not states:
        return []
    holders, params = sql_int_in("state", states)
    rows = fetch_all(db, "SELECT id FROM projects WHERE runner_on IN (" + holders + ") ORDER BY id ASC", params)
    return [to_int(r["id"]) for r in rows]


def set_project_runner(db: Connection, project_id: int, on: bool) -> None:
    set_project_runner_state(db, project_id, 1 if on else 0)


def set_project_runner_state(db: Connection, project_id: int, state: int) -> None:
    if type(state) is not int or state not in (0, 1, 2):
        raise ValueError("Unknown runner state.")
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    db.execute("UPDATE projects SET runner_on = :on, updated_at = :now WHERE id = :id",
               {"on": state, "now": now_iso(), "id": project_id})


def project_auto_approve(project: dict) -> bool:
    return to_int(get(project, "auto_approve", 0)) == 1


def project_agents_direct(project: dict) -> bool:
    """True when owners' agents may change tickets and requirements without a proposal."""
    return to_int(get(project, "agents_direct", 0)) == 1


def set_project_agents_direct(db: Connection, project_id: int, on: bool) -> None:
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    db.execute("UPDATE projects SET agents_direct = :on, updated_at = :now WHERE id = :id",
               {"on": 1 if on else 0, "now": now_iso(), "id": project_id})


def project_hidden(project: dict) -> bool:
    """True when only members, invited people and the admin may know the project exists."""
    return to_int(get(project, "hidden", 0)) == 1


def set_project_hidden(db: Connection, project_id: int, on: bool) -> None:
    """Hiding also turns the public board off, in the same statement. A share link is left alone."""
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    db.execute("""UPDATE projects SET hidden = :on, public_board = CASE WHEN :on = 1 THEN 0 ELSE public_board END,
                  updated_at = :now WHERE id = :id""", {"on": 1 if on else 0, "now": now_iso(), "id": project_id})


def set_project_auto_approve(db: Connection, project_id: int, on: bool) -> None:
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    db.execute("UPDATE projects SET auto_approve = :on, updated_at = :now WHERE id = :id",
               {"on": 1 if on else 0, "now": now_iso(), "id": project_id})


def project_human_interview(project: dict) -> bool:
    return to_int(get(project, "human_interview", 0)) == 1


def project_testing_branch(project: dict) -> str:
    return trim(to_str(get(project, "testing_branch", "")))


def pull_request_base_branch(project: dict) -> str:
    """The branch pull requests for implement jobs should target."""
    testing = project_testing_branch(project)
    if project_human_interview(project) and testing != "":
        return testing
    return trim(to_str(get(project, "base_branch", ""))) or "main"


def clean_testing_branch(name: str) -> str:
    name = trim(name)
    if name == "":
        return ""
    if re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", name) is None:
        raise ValueError("The testing branch must be a branch name.")
    return name


def set_project_human_interview(db: Connection, project_id: int, on: bool, testing_branch: str) -> None:
    project = project_by_id(db, project_id)
    if project is None:
        raise ValueError("That project does not exist.")
    branch = clean_testing_branch(testing_branch) if on else project_testing_branch(project)
    if on and branch == "":
        raise ValueError("Set a testing branch when human interview is allowed.")
    db.execute("""UPDATE projects SET human_interview = :on, testing_branch = :branch, updated_at = :now
                  WHERE id = :id""", {"on": 1 if on else 0, "branch": branch, "now": now_iso(), "id": project_id})


def merge_to_base_allowed(project: dict, pr_base_ref: str) -> bool:
    """When human interview is on, a pull request must not merge straight into the production base branch."""
    if not project_human_interview(project):
        return True
    base = trim(to_str(get(project, "base_branch", ""))) or "main"
    if pr_base_ref != base:
        return True
    return False


def project_parallel_limit(project: dict) -> int:
    n = to_int(get(project, "parallel", 1))
    if n < 1:
        return 1
    return 8 if n > 8 else n


def project_parallel(db: Connection, project_id: int) -> int:
    """How many of this project's tickets may be in progress at once. A ticket with no project stays at one."""
    if project_id < 1:
        return 1
    project = project_by_id(db, project_id)
    return 1 if project is None else project_parallel_limit(project)


def set_project_parallel(db: Connection, project_id: int, raw: str) -> None:
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    raw = trim(raw)
    if re.fullmatch(r"[1-8]", raw) is None:
        raise ValueError("Tickets at a time must be a whole number from 1 to 8.")
    db.execute("UPDATE projects SET parallel = :n, updated_at = :now WHERE id = :id",
               {"n": int(raw), "now": now_iso(), "id": project_id})


def create_project(db: Connection, name: str, directory: str, base_branch: str, checkout_skill: str, prefix: str,
                   copy_static_knowledge: bool = False, cypress_directory: str = "") -> dict:
    fields = clean_project_fields(name, directory, base_branch, checkout_skill, prefix, cypress_directory)
    now = now_iso()
    cur = db.execute(
        """INSERT INTO projects (name, directory, base_branch, checkout_skill, key_prefix, cypress_directory, created_at, updated_at)
         VALUES (:name, :directory, :base, :skill, :prefix, :cypress, :created, :updated) RETURNING id""",
        {
            "name": fields["name"],
            "directory": fields["directory"],
            "base": fields["base_branch"],
            "skill": fields["checkout_skill"],
            "prefix": fields["key_prefix"],
            "cypress": fields["cypress_directory"],
            "created": now,
            "updated": now,
        },
    )
    id = int(cur.fetchone()["id"])
    project = project_by_id(db, id)
    if project is None:
        raise RuntimeError("Could not create the project.")
    return project


def update_project(db: Connection, id: int, name: str, directory: str, base_branch: str, checkout_skill: str, prefix: str,
                   cypress_directory: str | None = None) -> None:
    """cypress_directory None keeps the stored value, so callers that do not know the field do not clear it."""
    existing = project_by_id(db, id)
    if existing is None:
        raise ValueError("That project does not exist.")
    fields = clean_project_fields(name, directory, base_branch, checkout_skill, prefix,
                                  cypress_directory if cypress_directory is not None else to_str(get(existing, "cypress_directory", "")))
    db.execute(
        """UPDATE projects SET name = :name, directory = :directory, base_branch = :base, checkout_skill = :skill,
            key_prefix = :prefix, cypress_directory = :cypress, updated_at = :updated
         WHERE id = :id""",
        {
            "name": fields["name"],
            "directory": fields["directory"],
            "base": fields["base_branch"],
            "skill": fields["checkout_skill"],
            "prefix": fields["key_prefix"],
            "cypress": fields["cypress_directory"],
            "updated": now_iso(),
            "id": id,
        },
    )


def delete_project(db: Connection, id: int) -> None:
    if project_by_id(db, id) is None:
        raise ValueError("That project does not exist.")
    if to_int(fetch_value(db, "SELECT COUNT(*) FROM tickets WHERE project_id = :id AND status = 'in_progress'", {"id": id})) > 0:
        raise ValueError("A ticket on this project is in progress.")
    if to_int(fetch_value(db, "SELECT COUNT(*) FROM tickets WHERE project_id = :id", {"id": id})) > 0:
        raise ValueError("Delete the tickets on this project first.")
    db.execute("DELETE FROM project_documents WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM project_skill_cache WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM project_knowledge_cache WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM project_design_cache WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM project_styles WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM epics WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM work_item_meta WHERE project_id = :id", {"id": id})
    db.execute("DELETE FROM projects WHERE id = :id", {"id": id})
    dir = project_storage_dir(id)
    if os.path.isdir(dir):
        for role in ("skills", "knowledge"):
            for file in glob.glob(glob.escape(dir + "/" + role) + "/*.md"):
                if os.path.isfile(file):
                    os.unlink(file)
        if os.path.isfile(project_style_path(id)):
            os.unlink(project_style_path(id))


def _realpath(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    return os.path.realpath(path)


def clean_project_fields(name: str, directory: str, base_branch: str, checkout_skill: str, prefix: str,
                         cypress_directory: str = "") -> dict[str, str]:
    from .tickets import ticket_prefix_ok

    name = trim(re.sub(r"\s+", " ", name, flags=re.A))
    if name == "" or text_length(name) > 80:
        raise ValueError("A project needs a name of 1 to 80 characters.")
    directory = trim(directory)
    if directory != "":
        if not os.path.isdir(directory):
            raise ValueError("The project directory was not found.")
        real = _realpath(directory)
        if real is None or not os.path.isdir(real):
            raise ValueError("The project directory was not found.")
        directory = real
    base_branch = trim(base_branch)
    if base_branch == "":
        base_branch = "main"
    if re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", base_branch) is None:
        raise ValueError("The base branch must be a branch name.")
    checkout_skill = trim(checkout_skill)
    if checkout_skill != "" and (".." in checkout_skill or checkout_skill.startswith("/")
                                 or re.fullmatch(r"[A-Za-z0-9._/-]{1,160}", checkout_skill) is None):
        raise ValueError("The checkout skill must be a path inside the project directory, or empty.")
    prefix = trim(prefix)
    if prefix == "":
        prefix = "T"
    if not ticket_prefix_ok(prefix):
        raise ValueError("Ticket prefix must start with a letter and use only letters and digits.")
    cypress_directory = trim(cypress_directory)
    if cypress_directory != "":
        real_cypress = _realpath(cypress_directory) if os.path.isdir(cypress_directory) else None
        if real_cypress is None or not os.path.isdir(real_cypress):
            raise ValueError("The Cypress tests directory was not found.")
        if directory != "" and (real_cypress == directory or real_cypress.startswith(directory.rstrip("/") + "/")):
            raise ValueError("The Cypress tests directory must be outside the project directory.")
        cypress_directory = real_cypress
    return {
        "name": name,
        "directory": directory,
        "base_branch": base_branch,
        "checkout_skill": checkout_skill,
        "key_prefix": prefix,
        "cypress_directory": cypress_directory,
    }


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
        return fh.read()


DEFAULT_TICKET_SKILL = "Branch name is the ticket key. Open one pull request and report with the report command.\n"


def seed_project_documents(db: Connection, project_id: int, copy_static_knowledge: bool) -> None:
    root = app_root()
    skill_file = root + "/docs/skill.md"
    skill = _read(skill_file) if os.path.isfile(skill_file) else DEFAULT_TICKET_SKILL
    save_project_document(db, project_id, 0, "skill", "Ticket skill", skill)
    if copy_static_knowledge:
        if os.path.isfile(root + "/docs/project-plan.md"):
            save_project_document(db, project_id, 0, "knowledge", "Project plan", _read(root + "/docs/project-plan.md"))
        if os.path.isfile(root + "/docs/big-picture.md"):
            save_project_document(db, project_id, 0, "knowledge", "Big picture", _read(root + "/docs/big-picture.md"))
        return
    save_project_document(db, project_id, 0, "knowledge", "Big picture", "What this project is, how it is built, and the words it uses.\n")


def list_project_documents(db: Connection, project_id: int, role: str = "") -> list[dict]:
    sql = "SELECT * FROM project_documents WHERE project_id = :project"
    params: dict[str, Any] = {"project": project_id}
    if role != "":
        sql += " AND role = :role"
        params["role"] = role
    sql += " ORDER BY sort_order ASC, id ASC"
    return fetch_all(db, sql, params)


def save_project_document(db: Connection, project_id: int, id: int, role: str, title: str, body: str) -> int:
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    if role != "skill" and role != "knowledge":
        raise ValueError("A document is a skill or knowledge.")
    title = trim(re.sub(r"\s+", " ", title, flags=re.A))
    if title == "" or text_length(title) > 120:
        raise ValueError("A document needs a title of 1 to 120 characters.")
    body = body.replace("\r\n", "\n")
    if text_length(body) > 400000:
        raise ValueError("A document must be 400000 characters or fewer.")
    now = now_iso()
    if id > 0:
        cur = db.execute(
            """UPDATE project_documents SET role = :role, title = :title, body = :body, updated_at = :updated
             WHERE id = :id AND project_id = :project""",
            {"role": role, "title": title, "body": body, "updated": now, "id": id, "project": project_id},
        )
        if cur.rowcount != 1:
            if fetch_one(db, "SELECT id FROM project_documents WHERE id = :id AND project_id = :project",
                         {"id": id, "project": project_id}) is None:
                raise ValueError("That document does not exist.")
    else:
        sort = to_int(fetch_value(db, "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM project_documents WHERE project_id = :project",
                                  {"project": project_id}))
        cur = db.execute(
            """INSERT INTO project_documents (project_id, role, title, body, sort_order, updated_at)
             VALUES (:project, :role, :title, :body, :sort, :updated) RETURNING id""",
            {"project": project_id, "role": role, "title": title, "body": body, "sort": sort, "updated": now},
        )
        id = int(cur.fetchone()["id"])
    materialize_project_documents(db, project_id)
    return id


def delete_project_document(db: Connection, project_id: int, id: int) -> None:
    cur = db.execute("DELETE FROM project_documents WHERE id = :id AND project_id = :project", {"id": id, "project": project_id})
    if cur.rowcount != 1:
        raise ValueError("That document does not exist.")
    for role in ("skills", "knowledge"):
        path = project_document_path(project_id, id, role)
        if os.path.isfile(path):
            os.unlink(path)


def project_storage_dir(project_id: int) -> str:
    override = os.environ.get("PROJECT_STORAGE", "")
    base = override if override != "" else data_dir() + "/projects"
    return base.rstrip("/") + "/" + str(project_id)


def project_document_path(project_id: int, id: int, role: str) -> str:
    folder = "knowledge" if role == "knowledge" else "skills"
    return project_storage_dir(project_id) + "/" + folder + "/" + str(id) + ".md"


def _write(path: str, body: str, error: str) -> None:
    directory = os.path.dirname(path)
    try:
        if not os.path.isdir(directory):
            os.makedirs(directory, mode=0o700, exist_ok=True)
        with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(body)
    except OSError:
        raise RuntimeError(error) from None


def materialize_project_documents(db: Connection, project_id: int) -> list[dict[str, str]]:
    """Write the project's skills and knowledge where the agent can read them. Returns [{role, title, path}]."""
    written = []
    keep: dict[str, dict[str, bool]] = {"skills": {}, "knowledge": {}}
    for doc in list_project_documents(db, project_id):
        role = "knowledge" if to_str(doc["role"]) == "knowledge" else "skills"
        path = project_document_path(project_id, to_int(doc["id"]), role)
        _write(path, to_str(doc["body"]), "Could not store the project documents.")
        keep[role][to_str(doc["id"])] = True
        written.append({
            "role": "knowledge" if role == "knowledge" else "skill",
            "title": to_str(doc["title"]),
            "path": path,
        })
    root = project_storage_dir(project_id)
    for role in ("skills", "knowledge"):
        for file in sorted(glob.glob(glob.escape(root + "/" + role) + "/*.md")):
            id = os.path.basename(file)[: -len(".md")]
            if id not in keep[role] and os.path.isfile(file):
                os.unlink(file)
    return written


def project_style(db: Connection, project_id: int) -> str:
    """The project's style page, or '' when it has none. It is optional."""
    body = fetch_value(db, "SELECT body FROM project_styles WHERE project_id = :project", {"project": project_id})
    return body if isinstance(body, str) else ""


def project_style_path(project_id: int) -> str:
    return project_storage_dir(project_id) + "/style/style.html"


def save_project_style(db: Connection, project_id: int, body: str) -> None:
    """Save the style page. An empty body removes it."""
    if project_by_id(db, project_id) is None:
        raise ValueError("That project does not exist.")
    body = body.replace("\r\n", "\n")
    if trim(body) == "":
        db.execute("DELETE FROM project_styles WHERE project_id = :project", {"project": project_id})
    else:
        if len(body.encode("utf-8", "surrogateescape")) > 2000000:
            raise ValueError("The style page must be 2 MB or smaller. Link large images instead of embedding them.")
        db.execute(
            """INSERT INTO project_styles (project_id, body, updated_at) VALUES (:project, :body, :updated)
             ON CONFLICT(project_id) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at""",
            {"project": project_id, "body": body, "updated": now_iso()},
        )
    materialize_project_style(db, project_id)


def materialize_project_style(db: Connection, project_id: int) -> str:
    """Write the style page where the agent can read it. Returns its path, or '' when the project has none."""
    path = project_style_path(project_id)
    body = project_style(db, project_id)
    if body == "":
        if os.path.isfile(path):
            os.unlink(path)
        return ""
    _write(path, body, "Could not store the style page.")
    return path


def agent_config_for_project(db: Connection, project: dict) -> dict:
    """Agent settings for one project. Skills and knowledge are files, not the app's fixed docs."""
    root = app_root()
    documents = materialize_project_documents(db, to_int(project["id"]))
    skill_path = root + "/backend/ticket_runner/briefs/rules.md"
    for doc in documents:
        if doc["role"] == "skill":
            skill_path = doc["path"]
            break
    agent = os.environ.get("AGENT_BIN", "")
    return {
        "agent_bin": agent if agent != "" else "agent",
        "cli_command": cli_command(),
        "app_root": root,
        "repo_path": to_str(project["directory"]),
        "base_branch": to_str(project["base_branch"]),
        "skill_path": skill_path,
        "project_skill": to_str(project["checkout_skill"]),
        "cypress_path": to_str(get(project, "cypress_directory", "")),
        "style_path": materialize_project_style(db, to_int(project["id"])),
        "skill_template": root + "/templates/project-skill/SKILL.md",
        "plan_path": "",
        "big_picture_path": "",
        "documents": documents,
        "log_path": root + "/data/agent.log",
        "pid_path": root + "/data/agent.pid",
        "auto_approve": project_auto_approve(project),
    }
