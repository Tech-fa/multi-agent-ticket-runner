"""Briefs: what an agent on someone's machine is told for a job (implement, review, draft).

The templates are ticket_runner/briefs/*.md (string.Template, `${name}`). A brief holds the ticket's own blocks
(the same ones the server-run agent's prompt has, from agent.ticket_prompt_blocks), the project's skills from
ticket-runner.yml, and the standing rules (rules.md, the remote version of docs/skill.md). Implement and review
briefs also hold code-quality.md, the same for every project.

A brief never holds a server path or a token. `<clone>` stands for the agent's own clone; `trun` may replace it.
"""

from __future__ import annotations

import os
from string import Template
from typing import Any

from ..db import Connection, fetch_one
from ..coerce import to_int, to_str, trim
from .untrusted import wrap_untrusted

BRIEFS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "briefs")


def template(name: str) -> Template:
    with open(os.path.join(BRIEFS_DIR, name + ".md"), encoding="utf-8") as fh:
        return Template(fh.read())


def _render(name: str, values: dict[str, Any]) -> str:
    return template(name).safe_substitute({k: to_str(v) for k, v in values.items()})


def knowledge_path(config: dict) -> str:
    """The knowledge folder or file, or '' when knowledge is off."""
    from .project_config import knowledge_target

    return knowledge_target(config)


def knowledge_block(config: dict, kind: str) -> str:
    """What the brief says about the project's knowledge pages."""
    path = knowledge_path(config)
    if path == "":
        return ""
    folder = path if path.endswith("/") or not path.lower().endswith(".md") else ""
    if folder and not folder.endswith("/"):
        folder += "/"
    readme = (folder + "README.md") if folder else path
    lines = [
        "Read `" + readme + "` first, then the pages about what this ticket touches.",
    ]
    if kind == "implement":
        lines.append(
            "When this ticket changes how the project behaves (an email, a scheduled job, a status, a permission, "
            "a setting, a screen, an API), update the matching page in the same pull request. Describe what exists now."
        )
        lines.append(
            "The server accepts done when the pull request changes a file under `" + (folder or path)
            + "`, or when its text has a `## Knowledge` section with one sentence saying why nothing needed to change. "
            "An empty section does not count."
        )
    elif kind == "review":
        lines.append("Check that the knowledge pages match the changed code, and fix them if they do not.")
    elif kind == "draft":
        lines.append("Use those pages so the tickets fit how the project behaves now.")
    return "\n".join(lines)


def skills_block(config: dict) -> str:
    """The skills ticket-runner.yml lists, paths in the clone."""
    skills = config.get("skills") if isinstance(config.get("skills"), dict) else {}
    always = [str(p) for p in skills.get("always") or []]
    relevant = [str(p) for p in skills.get("when_relevant") or []]
    lines = []
    if always:
        lines.append("Always read (paths in the clone; a path ending in / is every .md file under it):")
        lines += ["- always: `" + p + "`" for p in always]
    if relevant:
        lines.append("Read when the work touches what it covers:")
        lines += ["- when_relevant: `" + p + "`" for p in relevant]
    return "\n".join(lines) if lines else "None listed. Read `AGENTS.md` if the clone has one."


def _test_cmd(config: dict) -> str:
    return trim(to_str(config.get("test") or ""))


def _pr_config(config: dict) -> dict:
    return config.get("pull_request") if isinstance(config.get("pull_request"), dict) else {}


def _author_login(db: Connection, ticket: dict) -> str:
    """The ticket author's GitHub login, or '' when the ticket has no author."""
    uid = ticket.get("author_user_id")
    if uid is None or to_int(uid) < 1:
        return ""
    row = fetch_one(db, "SELECT login FROM users WHERE id = :id", {"id": int(uid)})
    return "" if row is None else to_str(row.get("login"))


def _ticket_for_blocks(db: Connection, ticket: dict) -> dict:
    """The ticket with what ticket_prompt_blocks reads: work item, bug reference, attachments as API URLs."""
    from .runner import bug_reference
    from .tickets import list_ticket_attachments
    from .workitems import list_epics, ticket_spec, work_item_meta

    out = dict(ticket)
    key = to_str(ticket.get("ticket_key"))
    out["author_login"] = _author_login(db, ticket)
    out["attachments"] = [{"filename": str(f["filename"]), "url": "/api/files/" + str(int(f["id"]))}
                          for f in list_ticket_attachments(db, key)]
    spec = ticket_spec(ticket)
    project_id = to_int(ticket.get("project_id") or 0)
    if spec is not None:
        out["work_item"] = {"spec": spec, "epic": list_epics(db, project_id).get(to_str(ticket.get("epic") or "")),
                            "meta": work_item_meta(db, project_id)}
    if trim(to_str(ticket.get("bug_of") or "")) != "":
        ref = bug_reference(db, to_str(ticket["bug_of"]), None)
        if isinstance(ref, dict):
            ref.update({"log_path": "", "log_bytes": 0, "commits": []})  # no server paths
        out["bug_ref"] = ref
    return out


def _blocks(db: Connection, ticket: dict, review: bool = False) -> tuple[str, str]:
    from .agent import ticket_prompt_blocks

    source = _ticket_for_blocks(db, ticket)
    if review:
        source["pr_urls"] = ""  # the reviewer's brief names the pull request itself
    from .members import approved_logins

    members = approved_logins(db, to_int(ticket.get("project_id") or 0))
    b = ticket_prompt_blocks(source, remote=True, members=members)
    parts = [b["dependencies"], b["bug"], b["work_item"], b["attachments"]]
    if not review:
        parts += [b["previous"], b["chat"], b["review"]]
    else:
        if b["review"]:
            parts.append(b["review"].replace(REVIEW_HEADER, "Earlier review comments. Check that the pull request addresses each one.", 1))
        note = to_str(ticket.get("help_note") or "").strip()
        if to_int(ticket.get("help_attempts") or 0) > 0 and note:
            parts.append(
                "\nAn earlier review of this ticket got stuck. The notes, oldest first:\n"
                + wrap_untrusted("earlier-agent-notes", note, author="earlier agents and people")
                + "\n"
            )
    description = b["description"] or "(no description)"
    return description, "".join(p for p in parts if p)


REVIEW_HEADER = ("Review comments on the open pull request. Address every one. They are saved on this ticket, and they are"
                 " why it is back in to-do. Keep the same branch and update the same pull request.")


def rules_block(key: str, base: str, config: dict, ticket: dict | None = None) -> str:
    from .workitems import ticket_acceptance_ids, ticket_requirement_ids

    test = _test_cmd(config)
    sections = ["  - `## Testing`: the exact test command."]
    if ticket is not None and ticket_acceptance_ids(ticket):
        sections.append("  - `## Acceptance criteria`: one line per criterion (" + ", ".join(ticket_acceptance_ids(ticket))
                        + "), how it was verified and the result.")
    if ticket is not None and ticket_requirement_ids(ticket):
        sections.append("  - `## Requirements`: one line per requirement (" + ", ".join(ticket_requirement_ids(ticket))
                        + "), how it is met.")
    for name in _pr_config(config).get("required_sections") or []:
        if str(name).lower() not in ("testing", "acceptance criteria", "requirements"):
            sections.append("  - `## " + str(name) + "` (ticket-runner.yml requires it).")
    skill = trim(to_str(_pr_config(config).get("skill_must_change") or ""))
    skill_rule = ("" if skill == "" else
                  "- Update `" + skill + "` in this pull request: what the ticket added or changed (structure, commands, "
                  "decisions, gotchas) and a changelog line `" + key + ": what changed`. Done is refused without it.\n")
    build = [str(c) for c in config.get("build") or []]
    if build:
        skill_rule += "- The project must build. Run " + "; ".join("`" + c + "`" for c in build) + " and fix every error before you push.\n"
    else:
        skill_rule += "- Take the build commands from `AGENTS.md`. Run them and fix every error before you push.\n"
    test_rule = ("- Run the project's tests: `" + test + "`. Put it under `## Testing` and pass it as `--test-cmd`."
                 if test else
                 "- Take the test command from `AGENTS.md`. Use the project's real test suite (not `true` or `echo`), "
                 "the smallest one that covers this ticket.")
    return _render("rules", {"key": key, "base": base, "sections": "\n".join(sections), "skill_rule": skill_rule,
                             "test_rule": test_rule})


def implement_brief(db: Connection, project: dict, ticket: dict, config: dict) -> str:
    from .design import implement_design_line

    from .projects import pull_request_base_branch

    key = to_str(ticket.get("ticket_key"))
    base = pull_request_base_branch(project)
    description, blocks = _blocks(db, ticket)
    return _render("implement", {
        "key": key, "summary": to_str(ticket.get("summary")), "project": to_str(project.get("name")),
        "repo": to_str(project.get("github_repo")), "base": base, "description": description, "blocks": blocks,
        "skills": skills_block(config), "knowledge": knowledge_block(config, "implement"),
        "rules": rules_block(key, base, config, ticket),
        "test_cmd": _test_cmd(config) or "<the test command>", "design": implement_design_line(db, project, ticket),
        "security": template("security").template, "codeowners": codeowners_block(project),
        "code_quality": template("code-quality").template,
    })


def codeowners_block(project: dict) -> str:
    """The implement brief's CODEOWNERS section, or '' when the repository has none."""
    from .codeowners import protected_patterns

    patterns = protected_patterns(to_str(project.get("codeowners") or ""))
    if not patterns:
        return ""
    listed = ", ".join("`" + p + "`" for p in patterns)
    return ("## Protected paths\n\n"
            "This repository's CODEOWNERS protects " + listed + ". Keep changes to them out of the pull request "
            "unless the ticket needs them, because they wait for a person.\n")


def review_brief(db: Connection, project: dict, ticket: dict, config: dict, solo: bool) -> str:
    from .design import review_design_line
    from .review import ticket_pr_list

    key = to_str(ticket.get("ticket_key"))
    urls = ticket_pr_list(to_str(ticket.get("pr_urls") or ""))
    number = urls[0].rstrip("/").rsplit("/", 1)[-1] if urls else "<number>"
    description, blocks = _blocks(db, ticket, review=True)
    merge_method = to_str((config.get("review") or {}).get("merge_method") or "merge")
    # The reviewer fixes what it finds and pushes to the pull request, so there is no "request changes" here:
    # sending the ticket back to the author is what made tickets bounce between agents.
    if solo:
        review_commands = (
            "   - GitHub does not let this account approve this pull request (you are reviewing your own work, or the pull\n"
            "     request and the review would both be the server's GitHub App), so post a comment review instead:\n"
            f"     `gh pr review {number} --comment --body \"Approved: <what you checked>\"`."
        )
        report_commands = (
            "   - approved and merged: `trun report review --commented-approve --merged`\n"
            "   - approved, not merged yet (the branch is behind, or CI still running): `trun report review --commented-approve`"
        )
        owner_review_command = "   `trun report review --commented-approve`"
    else:
        review_commands = f"   - `gh pr review {number} --approve --body \"<what you checked, the user test, your fixes>\"`"
        report_commands = (
            "   - approved and merged: `trun report review --approved --merged`\n"
            "   - approved, not merged yet (the branch is behind, or CI still running): `trun report review --approved`"
        )
        owner_review_command = "   `trun report review --approved`"
    return _render("review", {
        "key": key, "summary": to_str(ticket.get("summary")), "project": to_str(project.get("name")),
        "repo": to_str(project.get("github_repo")), "pr_urls": " ".join(urls) or "(none)", "pr_number": number,
        "description": description, "blocks": blocks, "skills": skills_block(config),
        "knowledge": knowledge_block(config, "review"),
        "test_cmd": _test_cmd(config) or "the project's test suite",
        "merge_method": merge_method, "review_commands": review_commands, "report_commands": report_commands,
        "owner_review_command": owner_review_command,
        "design": review_design_line(db, project, ticket), "user_test": _user_test(config, ticket),
        "security": template("security").template, "code_quality": template("code-quality").template,
    })


def _indented(text: str) -> str:
    return "\n".join("     " + line.rstrip() for line in text.splitlines() if line.strip())


def _user_test(config: dict, ticket: dict) -> str:
    """Step 4's first lines: what the ticket needs and says about its test, then the project's own instructions for
    using what it builds, or how to find them."""
    from .tickets import TEST_NEEDS, ticket_test_needs

    out: list[str] = []
    needs = ticket_test_needs(ticket)
    if needs:
        out.append("   - This ticket's test needs: " + "; ".join(n + " (" + TEST_NEEDS[n].lower() + ")" for n in needs)
                   + ". You were given it because your agent can do that: do it, do not skip it.")
    own = trim(to_str(ticket.get("test_instructions") or ""))
    if own:
        out.append("   - This ticket says how to test it:\n"
                   + wrap_untrusted("test-instructions", _indented(own), author="the ticket"))
    text = trim(to_str((config.get("review") or {}).get("user_test") or ""))
    if text:
        out.append("   - This project says how to start and use it (`review.user_test` in ticket-runner.yml):\n"
                   + _indented(text))
    if out:
        return "\n".join(out)
    return ("   - Find out how from the README, AGENTS.md and the project skills. A web app: start it and open it in a\n"
            "     browser (use a browser tool if you have one), then click through the pages the ticket changed. A\n"
            "     command-line program: build it and run the commands. A library or API: write a small script that\n"
            "     calls it the way a user would. Use the services the setup started.")


def draft_brief(db: Connection, project: dict, draft: dict, config: dict) -> str:
    from .drafts import draft_context_markdown

    context = draft_context_markdown(db, project, draft, remote=True)
    return _render("draft", {
        "draft_id": to_int(draft.get("id")), "project": to_str(project.get("name")),
        "repo": to_str(project.get("github_repo")), "base": to_str(project.get("base_branch") or "main"),
        "skills": skills_block(config), "knowledge": knowledge_block(config, "draft"),
        "context": context.replace("# Draft tickets for requirements\n", "", 1),
        "security": template("security").template,
    })
