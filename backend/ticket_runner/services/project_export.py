"""Export to repo: the project documents the server holds today (skills, knowledge hub, style page) as files,
plus a first ticket-runner.yml built from them. The server never writes to GitHub, so it only hands the files
out (JSON or a zip); `trun export` commits them in a pull request.
"""

from __future__ import annotations

import io
import os
import re
import zipfile

import yaml

from ..db import Connection
from ..config import app_root
from .project_config import CONFIG_FILE, parse_config


def _slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:60].strip("-") or "document"


def _unique(path: str, taken: set[str]) -> str:
    if path not in taken:
        taken.add(path)
        return path
    stem, dot, ext = path.rpartition(".")
    n = 2
    while f"{stem}-{n}{dot}{ext}" in taken:
        n += 1
    taken.add(f"{stem}-{n}{dot}{ext}")
    return f"{stem}-{n}{dot}{ext}"


def _runner_rules() -> str:
    """The standing ticket rules (docs/skill.md). The server serves these in every brief, so they are not exported."""
    path = os.path.join(app_root(), "docs", "skill.md")
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            return fh.read()
    except OSError:
        return ""


def _checkout_skill_body(project: dict) -> str:
    directory = str(project.get("directory") or "")
    skill = str(project.get("checkout_skill") or "")
    if directory == "" or skill == "":
        return ""
    path = os.path.join(directory, skill)
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            return fh.read()
    except OSError:
        return ""


def export_files(db: Connection, project: dict) -> list[dict[str, str]]:
    """[{path, content}] to add to the repository."""
    from .projects import DEFAULT_TICKET_SKILL, list_project_documents, project_style
    from .prverify import (
        declared_after_merge_commands,
        declared_build_commands,
        declared_cleanup_commands,
        declared_pr_sections,
    )

    project_id = int(project["id"])
    rules = {r for r in (_runner_rules().replace("\r\n", "\n").strip(), DEFAULT_TICKET_SKILL.strip()) if r != ""}
    taken: set[str] = {CONFIG_FILE, "AGENTS.md", "CLAUDE.md", "docs/knowledge/README.md"}
    files: list[dict[str, str]] = []
    skills: list[str] = []
    knowledge: list[str] = []
    skill_bodies: list[str] = []
    for doc in list_project_documents(db, project_id):
        body = str(doc["body"])
        if str(doc["role"]) == "skill":
            skill_bodies.append(body)
            if body.replace("\r\n", "\n").strip() in rules:
                continue  # the runner's own rules, served by the server
            path = _unique(".agents/skills/" + _slug(str(doc["title"])) + "/SKILL.md", taken)
            skills.append(path)
        else:
            path = _unique("docs/knowledge/" + _slug(str(doc["title"])) + ".md", taken)
            knowledge.append(path)
        files.append({"path": path, "content": body if body.endswith("\n") or body == "" else body + "\n"})
    style = project_style(db, project_id)
    if style != "":
        path = _unique("docs/style.html", taken)
        knowledge.append(path)
        files.append({"path": path, "content": style})
    from .knowledge import layout_text

    layout = layout_text()
    files.append({"path": "AGENTS.md", "content": (
        "# " + str(project.get("name") or "Project") + "\n\n"
        "How this project behaves now is in `docs/knowledge/`.\n\n"
        "## Layout\n\n" + layout
    )})
    files.append({"path": "CLAUDE.md", "content": "@AGENTS.md\n"})
    if not any(f["path"] == "docs/knowledge/README.md" for f in files):
        listing = "\n".join("- [" + p.rsplit("/", 1)[-1] + "](" + p.rsplit("/", 1)[-1] + ")"
                            for p in knowledge if p.startswith("docs/knowledge/") and p.endswith(".md"))
        files.append({"path": "docs/knowledge/README.md", "content": (
            "# How this project behaves now\n\n" + layout + ("\n" + listing + "\n" if listing else "")
        )})
        knowledge.append("docs/knowledge/README.md")
    checkout_body = _checkout_skill_body(project)
    if checkout_body != "":
        skill_bodies.append(checkout_body)

    checkout_skill = str(project.get("checkout_skill") or "").lstrip("/")
    always = [p for p in ([checkout_skill] if checkout_skill else []) + skills]
    config: dict = {
        "version": 1,
        "base_branch": str(project.get("base_branch") or "main"),
        "requires": ["git"],
        "skills": {"always": always or ["AGENTS.md"], "when_relevant": knowledge},
        "setup": [],
    }
    build = declared_build_commands(skill_bodies)
    if build:
        config["build"] = build
    cleanup = declared_cleanup_commands(skill_bodies)
    if cleanup:
        config["cleanup"] = cleanup
    after = declared_after_merge_commands(skill_bodies)
    if after:
        config["after_merge"] = after
    pull_request: dict = {"required_sections": declared_pr_sections(skill_bodies)}
    if checkout_skill:
        pull_request["skill_must_change"] = checkout_skill
    config["pull_request"] = pull_request
    config["review"] = {"merge_method": "merge"}
    text = ("# ticket-runner.yml: how agents work in this repository. Written by ticket-runner's export from the\n"
            "# project settings. Change it through pull requests. Set `test` to the command that runs the tests.\n"
            + yaml.safe_dump(config, sort_keys=False, allow_unicode=True, default_flow_style=False))
    parse_config(text)  # what we hand out must be valid
    files.insert(0, {"path": CONFIG_FILE, "content": text})
    return files


def export_zip(files: list[dict[str, str]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.writestr(f["path"], f["content"])
    return buffer.getvalue()
