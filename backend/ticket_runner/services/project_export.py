"""Export to repo: the knowledge layout, moved saved documents, and ticket-runner.yml only when settings
differ from the defaults. The server never writes to GitHub, so it only hands the files out (JSON or a zip);
`trun export` commits them in a pull request and never overwrites a file that is already in the clone.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile

import yaml

from ..config import app_root
from ..db import Connection
from .project_config import CONFIG_FILE, config_json, default_config, parse_config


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


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            return fh.read()
    except OSError:
        return ""


def _template(rel: str) -> str:
    return _read(os.path.join(app_root(), "templates", "knowledge", rel))


def default_ticket_skill() -> str:
    from .projects import DEFAULT_TICKET_SKILL

    rules = _read(os.path.join(app_root(), "docs", "skill.md"))
    return (rules or DEFAULT_TICKET_SKILL).replace("\r\n", "\n").strip()


def default_big_picture() -> str:
    return "What this project is, how it is built, and the words it uses.\n".strip()


# SHA-256 of the stripped docs/skill.md that older servers copied into "Ticket skill".
# The file is gone; existing projects still hold that copy.
OLD_DEFAULT_TICKET_SKILL_SHA256 = "a16f47f5df44129a72884fcbe238d6b107b6ad6d0edc8b4e4ab01c8333eaf5b0"


def is_default_document(doc: dict) -> bool:
    """True for the two documents the server used to create: the Ticket skill and the one-line Big picture."""
    title = str(doc.get("title") or "")
    body = str(doc.get("body") or "").replace("\r\n", "\n").strip()
    role = str(doc.get("role") or "")
    if role == "skill" and title == "Ticket skill":
        if body in {default_ticket_skill(), "Branch name is the ticket key. Open one pull request and report with the report command."}:
            return True
        if hashlib.sha256(body.encode("utf-8")).hexdigest() == OLD_DEFAULT_TICKET_SKILL_SHA256:
            return True
    if role == "knowledge" and title == "Big picture" and body == default_big_picture():
        return True
    return False


def _checkout_skill_body(project: dict) -> str:
    directory = str(project.get("directory") or "")
    skill = str(project.get("checkout_skill") or "")
    if directory == "" or skill == "":
        return ""
    return _read(os.path.join(directory, skill))


def _differing_config(project: dict, skill_bodies: list[str]) -> dict:
    """Keys whose saved settings differ from ProjectConfig defaults. Empty when nothing differs."""
    from .prverify import (
        declared_after_merge_commands,
        declared_build_commands,
        declared_cleanup_commands,
        declared_pr_sections,
    )

    defaults = config_json(default_config())
    out: dict = {}
    checkout_skill = str(project.get("checkout_skill") or "").lstrip("/")
    if checkout_skill:
        out["pull_request"] = {"skill_must_change": checkout_skill}
        out["skills"] = {"always": [checkout_skill]}
    sections = declared_pr_sections(skill_bodies)
    if sections:
        out.setdefault("pull_request", {})["required_sections"] = sections
    build = declared_build_commands(skill_bodies)
    if build and build != defaults["build"]:
        out["build"] = build
    cleanup = declared_cleanup_commands(skill_bodies)
    if cleanup:
        out["cleanup"] = cleanup
    after = declared_after_merge_commands(skill_bodies)
    if after:
        out["after_merge"] = after
    return out


def export_files(db: Connection, project: dict) -> list[dict[str, str]]:
    """[{path, content}] to add to the repository. Never includes a file the layout already names twice."""
    from .projects import list_project_documents, project_style

    project_id = int(project["id"])
    taken: set[str] = {CONFIG_FILE, "AGENTS.md", "CLAUDE.md", "docs/knowledge/README.md", "docs/knowledge/overview.md"}
    files: list[dict[str, str]] = []
    skill_bodies: list[str] = []
    moved_skills: list[str] = []
    moved_knowledge: list[str] = []

    from .knowledge import layout_text

    layout = layout_text()
    for rel in ("AGENTS.md", "CLAUDE.md", "docs/knowledge/README.md", "docs/knowledge/overview.md"):
        body = _template(rel)
        if body:
            if rel == "AGENTS.md" and layout.strip() not in body:
                body = body.rstrip() + "\n\n## Layout of project knowledge\n\n" + layout
            files.append({"path": rel, "content": body if body.endswith("\n") else body + "\n"})

    for doc in list_project_documents(db, project_id):
        body = str(doc["body"])
        skill_bodies.append(body)
        if is_default_document(doc):
            continue
        if str(doc["role"]) == "skill":
            path = _unique("docs/" + _slug(str(doc["title"])) + ".md", taken)
            moved_skills.append(path)
        else:
            path = _unique("docs/knowledge/" + _slug(str(doc["title"])) + ".md", taken)
            moved_knowledge.append(path)
        files.append({"path": path, "content": body if body.endswith("\n") or body == "" else body + "\n"})

    style = project_style(db, project_id)
    if style != "":
        path = _unique("docs/style.html", taken)
        files.append({"path": path, "content": style})

    checkout_body = _checkout_skill_body(project)
    if checkout_body != "":
        skill_bodies.append(checkout_body)

    extra = moved_skills + moved_knowledge
    if extra:
        agents = next((f for f in files if f["path"] == "AGENTS.md"), None)
        if agents is not None:
            links = "".join("- [" + p + "](" + p + ")\n" for p in extra)
            if "## Knowledge" in agents["content"]:
                agents["content"] = agents["content"].rstrip() + "\n" + links
            else:
                agents["content"] = agents["content"].rstrip() + "\n\n## Knowledge\n\n" + links
        readme = next((f for f in files if f["path"] == "docs/knowledge/README.md"), None)
        if readme is not None and moved_knowledge:
            listing = "".join("| [" + p.rsplit("/", 1)[-1] + "](" + p.rsplit("/", 1)[-1] + ") | moved from saved documents |\n"
                              for p in moved_knowledge)
            readme["content"] = readme["content"].rstrip() + "\n" + listing

    differing = _differing_config(project, skill_bodies)
    if differing:
        text = ("# ticket-runner.yml: only the settings that differ from ticket runner's defaults.\n"
                + yaml.safe_dump(differing, sort_keys=False, allow_unicode=True, default_flow_style=False))
        parse_config(text)
        files.insert(0, {"path": CONFIG_FILE, "content": text})
    return files


def export_zip(files: list[dict[str, str]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.writestr(f["path"], f["content"])
    return buffer.getvalue()
