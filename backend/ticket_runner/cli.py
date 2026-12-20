"""`ticket-runner`: the command line. Keeps the bin/*.php verbs, their flags, their output and exit codes.

    ticket-runner worker                 the background worker (bin/loop.php + bin/unstick.php)
    ticket-runner serve                  the web API and SPA (uvicorn)
    ticket-runner run                    one pass over every project (bin/run.php)
    ticket-runner review                 check pull requests in review (bin/review.php)
    ticket-runner watchdog               check in-progress agents once (bin/watchdog.php)
    ticket-runner unstick                one pass of the unstick duties
    ticket-runner report --key KEY ...   the agent's report (bin/report.php)
    ticket-runner pr create|list|body    pull requests for the checkout in the current directory (bin/pr.php; ghpr too)
    ticket-runner resource --key KEY ... register a process the agent started (bin/resource.php)
    ticket-runner cleanup [--key KEY [--dry-run]]   stop what agents left running (bin/cleanup.php)
    ticket-runner import [--file PATH] [--project ID] [--check]   import work items (bin/import.php)
    ticket-runner backfill-repos         fill each project's GitHub repo from its checkout's origin (no network)

Agents get these as `<python> -m ticket_runner.cli ...` or the venv's `ticket-runner` (agent.cli_command()).
"""

from __future__ import annotations

import os
import sys
from typing import Callable, List, Optional

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Ticket runner.")

# Commands whose arguments go unchanged to the ported PHP argument parser.
PASS_THROUGH = {"allow_extra_args": True, "ignore_unknown_options": True, "help_option_names": []}


def _fail(message: str) -> None:
    sys.stderr.write(message + "\n")
    sys.stderr.flush()
    raise typer.Exit(1)


def _out(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _with_db(fn: Callable) -> None:
    """boot(), open the database, run fn(db); any error is printed and exits 1, like the PHP scripts."""
    from .config import boot
    from .db import open_database

    try:
        boot()
        db = open_database()
    except Exception as e:  # noqa: BLE001 - PHP catches Throwable
        _fail(str(e))
        return
    try:
        fn(db)
    except typer.Exit:
        raise
    except Exception as e:  # noqa: BLE001
        _fail(str(e))
    finally:
        db.close()


def _cut(text: str, length: int) -> str:
    """substr($text, 0, $length) on bytes."""
    return text.encode()[:length].decode("utf-8", errors="ignore")


@app.command()
def worker() -> None:
    """Run the background worker until SIGTERM or SIGINT."""
    from .worker import worker_main

    raise typer.Exit(worker_main())


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Address to listen on."),
    port: int = typer.Option(8000, help="Port to listen on."),
    reload: bool = typer.Option(False, help="Reload on code changes (development)."),
    forwarded_allow_ips: str = typer.Option(
        "",
        help="Proxies whose X-Forwarded-For/-Proto are trusted (comma separated IPs or CIDRs). "
        "Default: FORWARDED_ALLOW_IPS, else TRUSTED_PROXIES, else 127.0.0.1.",
    ),
) -> None:
    """Serve the JSON API (and frontend/dist when it is built)."""
    import uvicorn

    from .config import boot, env_value

    boot()  # TRUSTED_PROXIES may come from .env
    trusted = forwarded_allow_ips or env_value("FORWARDED_ALLOW_IPS", "") or env_value("TRUSTED_PROXIES", "") or "127.0.0.1"
    uvicorn.run("ticket_runner.api.app:app", host=host, port=port, reload=reload, proxy_headers=True,
                forwarded_allow_ips=trusted)


@app.command()
def run() -> None:
    """One pass over every project: drafts, watch, cleanup, review, claim (bin/run.php)."""
    from .services.runner import run_once

    _with_db(lambda db: _out(run_once(db)))


@app.command()
def review() -> None:
    """Check the pull requests in review (bin/review.php)."""
    from .services.review import review_once

    def go(db) -> None:
        line = review_once(db)
        _out("no pull requests in review" if line == "" else line)

    _with_db(go)


@app.command()
def watchdog() -> None:
    """Check every in-progress agent once (bin/watchdog.php)."""
    from .services.runner import watch_once

    _with_db(lambda db: _out(watch_once(db)))


@app.command()
def unstick() -> None:
    """One pass of the unstick duties: watch, cleanup sweep, send runner failures back."""
    from .services.runner import recover_stuck_runner

    _with_db(lambda db: _out(recover_stuck_runner(db)))


@app.command(context_settings=PASS_THROUGH, add_help_option=False)
def report(ctx: typer.Context) -> None:
    """The agent's report: --key KEY --status done|need_help ... (bin/report.php)."""
    from .report_cli import report_main

    raise typer.Exit(report_main(["report", *ctx.args]))


def pr_main(argv: list[str]) -> int:
    """bin/pr.php. argv[0] is the program name. Returns the exit code."""
    from .config import boot
    from .services.bitbucket import bb_create_pr, bb_list_prs, bb_parse_remote, bb_update_body
    from .services.forge import (
        forge_bitbucket_client,
        forge_checkout_problem,
        forge_kind,
        forge_label,
        forge_redact,
        forge_remote,
        forge_with_github_token,
    )
    from .services.github import gh_bin, gh_create_pr, gh_git, gh_list_prs, gh_update_body, parse_ghpr_args

    try:
        boot()
        args = parse_ghpr_args(argv)
        cwd = os.getcwd()
        problem = forge_checkout_problem(cwd)
        if problem != "":
            raise RuntimeError("This checkout " + problem + ".")
        remote = forge_remote(cwd) or ""
        kind = forge_kind(remote)
        if args["body_file"] != "" and not os.path.isfile(args["body_file"]):
            raise RuntimeError("Body file was not found.")
        if args["body_file"] != "":
            with open(args["body_file"], encoding="utf-8", errors="replace", newline="") as fh:
                body = fh.read()
        else:
            body = args["body"]
        if args["command"] == "body" and forge_kind(args["url"]) != kind:
            raise ValueError("--url must be a " + forge_label(kind) + " pull request of this checkout.")
        head = args["head"] if args["head"] != "" else (gh_git(cwd, "rev-parse --abbrev-ref HEAD") or "")
        if args["command"] != "body" and head in ("", "HEAD"):
            raise RuntimeError("Could not tell which branch to use. Pass --head.")

        if kind == "bitbucket":
            client = forge_bitbucket_client(remote)
            workspace, repo = bb_parse_remote(remote) or ["", ""]
            if args["command"] == "body":
                bb_update_body(client, args["url"], body)
                out = [args["url"]]
            elif args["command"] == "list":
                out = bb_list_prs(client, workspace, repo, head, args["base"])
            else:
                out = [bb_create_pr(client, workspace, repo, head, args["base"], args["title"], body)]
        else:
            def github() -> list[str]:
                gh = gh_bin()
                if args["command"] == "body":
                    gh_update_body(gh, cwd, args["url"], args["body"], args["body_file"])
                    return [args["url"]]
                if args["command"] == "list":
                    return gh_list_prs(gh, cwd, args["base"], head)
                return [gh_create_pr(gh, cwd, args["base"], head, args["title"], args["body"], args["body_file"])]

            out = forge_with_github_token(remote, github)
        for url in out:
            sys.stdout.write(url + "\n")
        sys.stdout.flush()
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(forge_redact(str(e)) + "\n")
        sys.stderr.flush()
        return 1
    return 0


@app.command(context_settings=PASS_THROUGH, add_help_option=False)
def pr(ctx: typer.Context) -> None:
    """Open, find or update a pull request: create|list|body ... (bin/pr.php)."""
    raise typer.Exit(pr_main(["pr", *ctx.args]))


@app.command(context_settings=PASS_THROUGH, add_help_option=False, hidden=True)
def ghpr(ctx: typer.Context) -> None:
    """Old name of pr, kept so older prompts and skills still work (bin/ghpr.php)."""
    raise typer.Exit(pr_main(["ghpr", *ctx.args]))


@app.command()
def resource(
    key: str = typer.Option("", "--key", help="The ticket key."),
    pid: Optional[List[str]] = typer.Option(None, "--pid", help="A process id you started. Repeatable."),
    label: str = typer.Option("", "--label", help="What the process is."),
    list_: bool = typer.Option(False, "--list", help="List what of this ticket is running."),
) -> None:
    """Register a process the agent started so the runner stops it later (bin/resource.php)."""
    from .coerce import to_int
    from .services.resources import register_ticket_resource, ticket_resource_processes

    key = key.strip()

    def go(db) -> None:
        if list_:
            found = ticket_resource_processes(db, key)
            if not found:
                _out("Nothing of " + key + " is running.")
            for item in found:
                _out(str(item["pid"]) + "  " + item["reason"] + "  " + _cut(item["command"], 160))
            return
        if not pid:
            raise ValueError("Give --pid with the process id you started.")
        for one in pid:
            register_ticket_resource(db, key, to_int(one), label)
            _out("registered " + str(to_int(one)) + " for " + key)

    if key == "":
        _fail("Usage: resource --key KEY --pid PID [--label TEXT] | --key KEY --list")
    _with_db(go)


@app.command()
def cleanup(
    key: str = typer.Option("", "--key", help="Clean one ticket."),
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would be stopped."),
) -> None:
    """Stop what agents left running after their tickets and remove their temp folders (bin/cleanup.php)."""
    from .services.resources import cleanup_ticket_resources, sweep_ticket_resources
    from .services.tickets import load_ticket

    key = key.strip()

    def go(db) -> None:
        if key == "":
            line = sweep_ticket_resources(db)
            _out("nothing to clean" if line == "" else line)
            return
        ticket = load_ticket(db, key)
        if not dry_run and str(ticket["status"]) == "in_progress":
            raise ValueError(key + " is in progress. Stop it first, or use --dry-run to look.")
        found = cleanup_ticket_resources(db, key, dry_run)
        if not found:
            _out("Nothing of " + key + " is running.")
        for item in found:
            _out(("would stop " if dry_run else "stopped ") + str(item["pid"]) + "  " + item["reason"] + "  " + _cut(item["command"], 160))

    _with_db(go)


@app.command("import", context_settings=PASS_THROUGH, add_help_option=False)
def import_(ctx: typer.Context) -> None:
    """Import work items: [--file PATH] [--project ID] [--check] (bin/import.php)."""
    from .services.workitems import import_cli

    raise typer.Exit(import_cli(["import", *ctx.args]))


@app.command("backfill-repos")
def backfill_repos() -> None:
    """Fill github_repo (owner/name) of existing projects from their local checkout's origin. Reads only the
    local git config; makes no network calls."""
    from .services.github_sync import backfill_repos as fill

    def go(db) -> None:
        lines = fill(db)
        for line in lines or ["no projects"]:
            _out(line)

    _with_db(go)



@app.command("migrate-from-sqlite")
def migrate_from_sqlite(
    path: str = typer.Argument("", help="The SQLite file of the PHP app or the SQLite-era server. Default: SQLITE_PATH."),
    force: bool = typer.Option(False, "--force", help="Empty a Postgres database that already has rows, then copy."),
) -> None:
    """Copy an existing SQLite database into Postgres (DATABASE_URL) once: every table, ids kept, in one
    transaction. The file is only read (a temporary copy is migrated). Refuses a non-empty target without --force."""
    from .config import boot
    from .sqlite_legacy import migrate_from_sqlite as copy_all

    try:
        boot()
        path = path or os.environ.get("SQLITE_PATH", "")
        if path == "":
            raise ValueError("Give the SQLite file: ticket-runner migrate-from-sqlite PATH (or set SQLITE_PATH).")
        counts, adopted = copy_all(path, force=force)
    except Exception as e:  # noqa: BLE001
        _fail(str(e))
        return
    width = max(len(t) for t in counts)
    _out(f"{'table'.ljust(width)}  sqlite  postgres")
    for table, (lite, pg) in counts.items():
        _out(f"{table.ljust(width)}  {lite:>6}  {pg:>8}")
    mismatched = [t for t, (lite, pg) in counts.items() if lite != pg]
    if mismatched:
        _fail("Row counts differ for " + ", ".join(mismatched) + ".")
    if adopted is not None:
        _out(f"The tickets without a project now belong to the new project {adopted}.")
    _out("Copied. The SQLite file was not changed.")

def main() -> None:
    app()


if __name__ == "__main__":
    main()
