"""`trun project` and `trun requirement`: create and read projects, add and list requirements.

The same calls as the web app (POST /api/projects, POST /api/projects/{id}/requirements, ...), so the same rules:
only the admin creates projects; an owner's requirement is added directly and a member's becomes a proposal.
--json prints the server's answer as it is, for scripts.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

import click
import typer

from .client import ApiError

project_app = typer.Typer(no_args_is_help=True, help="Create and read projects (creating one needs the admin).")
requirement_app = typer.Typer(no_args_is_help=True, help="Add and list a project's requirements.")

KINDS = ("functional", "non-functional", "business", "constraint", "interface", "data", "transition")


def _main() -> Any:
    from . import main  # main registers these commands, so it is imported when they run

    return main


def _api() -> Any:
    return _main().api_from_config()


def _call(fn, *args: Any, browser: str = "", **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except ApiError as e:
        _main()._api_error(e, browser)


def _say(text: str) -> None:
    typer.echo(text)


def _print_json(data: Any) -> None:
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k != "_status"}
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


def project_line(p: dict) -> str:
    repo = str(p.get("github_repo") or "") or "no repository"
    if p.get("github_repo") and not p.get("installed"):
        repo += " (App not installed)"
    return f"{p.get('id')}  {p.get('name')}  {repo}  [{p.get('role') or '-'}]"


def project_slug(name: str) -> str:
    """The slug used in export filenames (same rules as the server)."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return slug[:60].strip("-") or "project"


def _project_matches(projects: list[dict], hint: str) -> list[dict]:
    hint = hint.strip()
    if not hint:
        return []
    if hint.isdigit():
        pid = int(hint)
        return [p for p in projects if int(p.get("id") or 0) == pid]
    low = hint.lower()
    by_slug = [p for p in projects if project_slug(str(p.get("name") or "")).lower() == low]
    if by_slug:
        return by_slug
    return [p for p in projects if str(p.get("name") or "").lower() == low]


def _project_choices(projects: list[dict]) -> str:
    return ", ".join(f"{project_slug(str(p.get('name') or ''))} ({p.get('name')}, id {p.get('id')})" for p in projects)


def choose_work_project(projects: list[dict], hint: str | None) -> dict:
    """The project for one `trun work` or `trun next` session: from --project (id, slug or name), or asked once."""
    main = _main()
    if not projects:
        main.fail("You are not in any project yet. Ask to join one in the web app.")
    if hint is not None and hint.strip():
        matches = _project_matches(projects, hint)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            main.fail(f"{hint!r} matches more than one project: {_project_choices(matches)}.")
        main.fail(f"No project matches {hint!r}. Your projects: {_project_choices(projects)}.")
    if len(projects) == 1:
        return projects[0]
    _say("Choose a project for this session (jobs from the others are not taken):")
    for p in projects:
        _say(f"  {p.get('id')}  {p.get('name')}  ({project_slug(str(p.get('name') or ''))})")
    try:
        answer = typer.prompt("Project (id, slug or name)", default="")
    except click.exceptions.Abort:
        main.fail("Cancelled.")
    matches = _project_matches(projects, answer)
    if len(matches) != 1:
        main.fail(f"Choose one project. Your projects: {_project_choices(projects)}.")
    return matches[0]


# --- trun project -------------------------------------------------------------------------------------------------

@project_app.command("create")
def project_create(name: str = typer.Option(..., "--name", help="The project's name."),
                   repo: str = typer.Option("", "--repo", help="owner/name on GitHub. The ticket-runner GitHub App must be installed on it."),
                   base: str = typer.Option("", "--base", help="The branch pull requests target (default main)."),
                   prefix: str = typer.Option("", "--prefix", help="Ticket keys start with it (default T)."),
                   parallel: Optional[int] = typer.Option(None, "--parallel", help="Tickets in progress at once, 1 to 8 (default 1)."),
                   review_threshold: Optional[int] = typer.Option(None, "--review-threshold", help="Agents review before implementing once this many pull requests wait, 1 to 50 (default 3)."),
                   auto_approve: Optional[bool] = typer.Option(None, "--auto-approve/--no-auto-approve", help="Legacy projects only: merge tickets in review without a person."),
                   design: bool = typer.Option(True, "--design/--no-design", help="The project has a UI and starts with a design theme (default). --no-design for an API or library: tickets never wait for a design."),
                   as_json: bool = typer.Option(False, "--json", help="Print the server's answer as JSON.")) -> None:
    """Create a project in the browser. A token cannot create one."""
    result = _call(_api().create_project, name, repo, base, prefix, parallel, review_threshold, auto_approve, design,
                   browser="Create the project in the browser: open the board and use Create project.")
    if as_json:
        _print_json(result)
        return
    p = result.get("project") or {}
    _say(f"Created project {p.get('id')}: {p.get('name')}"
         + (f" on {p.get('github_repo')}" if p.get("github_repo") else " (no repository yet)")
         + f", base {p.get('base_branch')}, keys {p.get('key_prefix')}-N.")
    _say("Next: add a ticket-runner.yml to the repository, then requirements: "
         f"trun requirement add --project {p.get('id')} --kind functional --text \"...\"")


@project_app.command("list")
def project_list(as_json: bool = typer.Option(False, "--json", help="Print the server's answer as JSON.")) -> None:
    """The projects you are in (every project for the admin)."""
    projects = _call(_api().projects)
    if as_json:
        _print_json(projects)
        return
    if not projects:
        _say("No projects yet. Ask to join one in the web app, or (the admin) trun project create.")
        return
    for p in projects:
        _say(project_line(p))


@project_app.command("show")
def project_show(project_id: int = typer.Argument(..., help="The project id."),
                 as_json: bool = typer.Option(False, "--json", help="Print the server's answer as JSON.")) -> None:
    """One project's settings and your role in it."""
    result = _call(_api().project, project_id)
    if as_json:
        _print_json(result)
        return
    p = result.get("project") or {}
    rows = [("Project", f"{p.get('id')}  {p.get('name')}"),
            ("Repository", (p.get("github_repo") or "none") + ("" if not p.get("github_repo") else
                                                              (" (App installed)" if p.get("installed") else " (App not installed)"))),
            ("Base branch", p.get("base_branch")),
            ("Ticket keys", f"{p.get('key_prefix')}-N"),
            ("Tickets at once", p.get("parallel")),
            ("Review threshold", p.get("review_threshold")),
            ("Auto-approve", "on" if p.get("auto_approve") else "off"),
            ("Design theme", "yes" if p.get("needs_design", True) else "not needed (no UI)"),
            ("Your role", p.get("role") or "-")]
    for label, value in rows:
        _say(f"{label + ':':<18}{value}")


# --- trun requirement ---------------------------------------------------------------------------------------------

@requirement_app.command("add")
def requirement_add(project: int = typer.Option(..., "--project", help="The project id."),
                    kind: str = typer.Option(..., "--kind", help="functional, non-functional, business, constraint, interface, data or transition."),
                    text: str = typer.Option(..., "--text", help="The requirement, 1 to 2000 characters."),
                    priority: str = typer.Option("", "--priority", help="must, should or could."),
                    area: str = typer.Option("", "--area", help="Up to 10 letters or digits, e.g. RSK (the id becomes FR-RSK-01)."),
                    rid: str = typer.Option("", "--id", help="The id, like FR-REG-04 (default: the next free one)."),
                    source: str = typer.Option("", "--source", help="Where it came from."),
                    reason: str = typer.Option("", "--reason", help="Why (the owners read it when you are a member)."),
                    as_json: bool = typer.Option(False, "--json", help="Print the server's answer as JSON.")) -> None:
    """Add a requirement. In a shared project this is a proposal until an owner approves it in the browser."""
    kind = kind.strip().lower().replace("_", "-")
    fields = {"id": rid, "area": area, "kind": kind, "priority": priority, "text": text, "source": source}
    result = _call(_api().add_requirement, project, fields, reason)
    if as_json:
        _print_json(result)
        return
    if result.get("proposal"):
        _say(f"Proposed (proposal #{result['proposal'].get('id')}): a project owner approves it in the browser.")
    else:
        _say(f"Added {result.get('id')}.")


@requirement_app.command("list")
def requirement_list(project: int = typer.Option(..., "--project", help="The project id."),
                     kind: str = typer.Option("", "--kind", help="Only this kind."),
                     state: str = typer.Option("", "--state", help="none, todo, in_progress, in_review, done or unproved."),
                     as_json: bool = typer.Option(False, "--json", help="Print the server's answer as JSON.")) -> None:
    """The project's requirements with the state of the tickets that deliver them."""
    page = _call(_api().requirements, project, kind.strip().lower().replace("_", "-"), state)
    rows = list(page.get("rows") or [])
    if as_json:
        _print_json(rows)
        return
    if not rows:
        _say("No requirements" + (" match." if kind or state else " yet."))
        return
    for row in rows:
        req = row.get("requirement") or {}
        tickets = ", ".join(str(t.get("key") or "") for t in row.get("tickets") or [] if t.get("key"))
        flags = " ".join(x for x in (req.get("priority") or "", req.get("kind") or "") if x)
        _say(f"{row.get('id'):<12} {row.get('state_label') or row.get('state'):<12} {flags:<24} {req.get('text')}"
             + (f"  [{tickets}]" if tickets else ""))
