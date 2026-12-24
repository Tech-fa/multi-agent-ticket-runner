"""`trun design`: a project's design theme (docs/design.md).

- `trun design themes`: the built-in starter themes.
- `trun design set --project ID (--theme ID | --describe TEXT)`: set the design in the browser.
- `trun design skip --project ID [--undo]`: skip the design in the browser.
- `trun design status --project ID`: missing, pending, ready or skipped, with the path and the design ticket.

The server never writes to the repository: the design page arrives through the design ticket's pull request, made by
a member's agent like any other ticket. --json prints the server's answer as it is, for scripts.

The request bodies are built here from fixed fields, like every body in client.py.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import typer

from .client import Api, ApiError

design_app = typer.Typer(no_args_is_help=True, help="A project's design theme: list starter themes, set it up, skip it.")

STATE_TEXT = {
    "missing": "No design yet. Set one up with `trun design set`, or `trun design skip` for a project without UI.",
    "pending": "Waiting for the design ticket. Other implement tickets of this project wait until it is done.",
    "ready": "Ready. Every implement brief tells the agent to read it before any UI work.",
    "skipped": "Skipped: this project has no design, and nothing waits for one.",
}


# --- the calls ------------------------------------------------------------------------------------------------

def themes(api: Api) -> list[dict]:
    return list((api._request("GET", "/api/design-themes") or {}).get("themes") or [])


def status(api: Api, project_id: int) -> dict:
    return api._request("GET", f"/api/projects/{int(project_id)}/design")


def set_design(api: Api, project_id: int, theme: str = "", description: str = "", reason: str = "") -> dict:
    body: dict[str, Any] = {"theme": str(theme)} if theme else {"description": str(description)}
    if reason:
        body["reason"] = str(reason)
    return api._request("POST", f"/api/projects/{int(project_id)}/design", body)


def skip(api: Api, project_id: int, undo: bool = False) -> dict:
    return api._request("DELETE" if undo else "POST", f"/api/projects/{int(project_id)}/design/skip")


# --- the commands ----------------------------------------------------------------------------------------------

def _main() -> Any:
    from . import main  # main registers these commands, so it is imported when they run

    return main


def _call(fn, *args: Any, browser: str = "", **kwargs: Any) -> Any:
    try:
        return fn(_main().api_from_config(), *args, **kwargs)
    except ApiError as e:
        _main()._api_error(e, browser)


def _say(text: str) -> None:
    typer.echo(text)


def _print_state(design: dict) -> None:
    state = str(design.get("state") or "")
    _say(f"Design: {state} ({design.get('path') or 'docs/design.html'})")
    _say(STATE_TEXT.get(state, ""))
    if design.get("ticket_key"):
        _say(f"Design ticket: {design['ticket_key']} ({str(design.get('ticket_status') or '').replace('_', ' ')})")
    request = design.get("request") or {}
    if request.get("theme"):
        _say("Starter theme: " + str(request["theme"]))
    elif request.get("description"):
        _say("Described look: " + str(request["description"]))
    if design.get("html_url"):
        _say("Page: " + str(design["html_url"]))


@design_app.command("themes")
def themes_cmd(as_json: bool = typer.Option(False, "--json", help="Print the server's JSON.")) -> None:
    """List the built-in starter themes."""
    found = _call(themes)
    if as_json:
        _say(json.dumps({"themes": found}, indent=2))
        return
    for t in found:
        _say(f"{t['id']:<16} {t['name']}: {t['description']}")


@design_app.command("status")
def status_cmd(project: int = typer.Option(..., "--project", help="The project id."),
               as_json: bool = typer.Option(False, "--json", help="Print the server's JSON.")) -> None:
    """Show the project's design state: missing, pending, ready or skipped."""
    answer = _call(status, project)
    if as_json:
        _say(json.dumps(answer, indent=2))
        return
    _print_state(answer.get("design") or {})


@design_app.command("set")
def set_cmd(project: int = typer.Option(..., "--project", help="The project id."),
            theme: Optional[str] = typer.Option(None, "--theme", help="A starter theme id (see `trun design themes`)."),
            describe: Optional[str] = typer.Option(None, "--describe", help="The look in words (10 to 4000 characters)."),
            reason: str = typer.Option("", "--reason", help="Why, for the owners (when it becomes a proposal)."),
            as_json: bool = typer.Option(False, "--json", help="Print the server's JSON.")) -> None:
    """Set up the design: a design ticket from a starter theme or from a description."""
    if bool(theme) == bool(describe):
        _main().fail("Pass --theme ID or --describe TEXT (one of them).")
    answer = _call(set_design, project, theme or "", describe or "", reason,
                   browser="Set the design in the browser, on the project's Settings page.")
    if as_json:
        _say(json.dumps(answer, indent=2))
        return
    if answer.get("proposal"):
        _say(str(answer.get("notice") or "Sent to the project owners for approval.")
             + f" Proposal {answer['proposal'].get('id')}.")
        return
    _say(str(answer.get("notice") or "Created " + str(answer.get("key")) + "."))
    _print_state(answer.get("design") or {})


@design_app.command("skip")
def skip_cmd(project: int = typer.Option(..., "--project", help="The project id."),
             undo: bool = typer.Option(False, "--undo", help="Stop skipping: the project wants a design after all."),
             as_json: bool = typer.Option(False, "--json", help="Print the server's JSON.")) -> None:
    """Skip the design for a project without UI (owners)."""
    answer = _call(skip, project, undo, browser="Set the design in the browser, on the project's Settings page.")
    if as_json:
        _say(json.dumps(answer, indent=2))
        return
    _say(str(answer.get("notice") or ""))
    _print_state(answer.get("design") or {})
