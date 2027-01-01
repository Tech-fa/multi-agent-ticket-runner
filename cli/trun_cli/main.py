"""The trun command line. See cli/README.md."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, List, Optional

import click
import typer

from . import adapters, agent_cmd, approve, config, custom, gh, identity, jobrun, limits, projconf, sandbox
from . import selfupdate, warm
from .client import Api, ApiError, BudgetReached, UpdateRequired, server_url_problem
from .relay import RelayApi, parent_alive
from .transcript import current_session, epoch, usage_from_transcripts
from .workspace import GitError, Workspace, git

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="Take tickets, reviews and merges from a ticket-runner server and run your own coding agent on them.")
report_app = typer.Typer(no_args_is_help=True, help="Finish the current job (run inside its workspace, or pass --key).")
propose_app = typer.Typer(no_args_is_help=True, help="Propose a ticket, an edit or a requirement.")
app.add_typer(report_app, name="report")
app.add_typer(propose_app, name="propose")
from .project_cmd import choose_work_project, project_app, project_slug, requirement_app  # noqa: E402
app.add_typer(project_app, name="project")
app.add_typer(requirement_app, name="requirement")
from .design_cmd import design_app  # noqa: E402 - trun design
app.add_typer(design_app, name="design")
app.add_typer(agent_cmd.agent_app, name="agent")

BACKOFF_START = 30.0
BACKOFF_MAX = 300.0
BUDGET_RECHECK = 15 * 60.0  # while the token budget is reached, look again this often (it may be raised)
EXIT_BUDGET = 3
_sleep = time.sleep  # the device-flow poll (tests replace it)
_now = time.time  # the work loop's clock (tests replace it)


def _wait(stop: threading.Event, seconds: float) -> bool:
    """The work loop's sleep: returns early (True) when stop is set. Tests replace it."""
    return stop.wait(seconds)


def say(text: str) -> None:
    typer.echo(text)


def fail(text: str, code: int = 1) -> None:
    typer.echo(text, err=True)
    raise typer.Exit(code)


def machine_name() -> str:
    return (os.environ.get("TRUN_MACHINE") or socket.gethostname().split(".")[0] or "machine")[:80]


def normalise_server(server: str) -> str:
    server = server.strip().rstrip("/")
    if "://" not in server:
        server = "https://" + server
    return server


def api_from_config(cfg: dict | None = None, server: str = "") -> Api:
    cfg = cfg or config.load()
    server = server or str(cfg.get("server") or "")
    if not server:
        fail("No server yet. Run `trun login https://your-ticket-runner` first.")
    problem = server_url_problem(server, from_config=True)
    if problem:
        fail(problem)
    token = config.read_token(server)
    if not token:
        fail(f"Not signed in to {server}. Run `trun login {server}`.")
    return Api(server, token)


BROWSER_ONLY = "Do this in the browser."


def _api_error(e: ApiError, browser: str = "") -> None:
    if e.status == 403 and e.message == BROWSER_ONLY and browser:
        fail("Error: " + browser)
    fail(("Error: " if e.status else "") + e.message)


# --- the token budget ------------------------------------------------------------------------------------------

def budget_summary(budget: dict) -> str:
    """2.1M of 2.0M this week; resets Mon 00:00 Europe/Berlin (the server's words, else a plain fallback)."""
    if budget.get("summary"):
        return str(budget["summary"])
    limit = budget.get("max_tokens")
    used = int(budget.get("used") or 0)
    if limit is None:
        return f"{used} tokens this {budget.get('period') or 'period'}; no limit"
    return f"{used} of {limit} tokens this {budget.get('period') or 'period'}; resets {budget.get('resets_at') or '?'}"


def budget_message(budget: dict) -> str:
    return "Token budget reached: " + budget_summary(budget)


def budget_pause(budget: dict, now: float) -> float:
    """How long to sleep before looking at the budget again: until the reset, at most BUDGET_RECHECK."""
    reset = epoch(budget.get("resets_at"))
    if reset is None:
        return BUDGET_RECHECK
    return max(1.0, min(BUDGET_RECHECK, reset - now))


def read_budget(api: Any, project_id: int) -> dict | None:
    """GET /api/projects/{id}/budget. None when the server has no budgets or could not be asked (it checks again
    when trun asks for a job). A signed-out token stops trun."""
    try:
        return api.budget(project_id)
    except ApiError as e:
        if e.status in (401, 403):
            fail(e.message)
        say(f"Could not read the token budget: {e.message}")
        return None


# --- the unattended-permissions warning ------------------------------------------------------------------------

UNATTENDED_WARNING = """\
Before trun runs an agent on this machine, read this once:

  * The agent ({agent}) runs UNATTENDED, with its permission prompts OFF ({flags}).
    It can run any command and edit any file it can reach, without asking you.
  * Jobs run inside a temporary clone under {work}, with a private TMPDIR. The clone is
    reset between jobs, keeps its installed packages, and is removed when trun stops.
    A file sandbox (bwrap on Linux, sandbox-exec on macOS) is on by default where the
    machine supports it: the agent can read most files, cannot read SSH keys, cloud
    credentials, browser profiles, password stores or trun's token, and can write only
    the workspace, package caches and its own state folders. sandbox = "off" turns it off.
  * When the server's GitHub App may write, the job uses a short-lived token for that repository
    (GH_CONFIG_DIR). When the App may only read, it uses YOUR git and GitHub (gh) credentials and
    pushes, opens, reviews and merges as your GitHub account.
  * The briefs come from the ticket-runner server and from the projects' repositories. Only work for
    projects and people you trust.
"""


PERMISSION_FLAGS = {"claude": "--permission-mode bypassPermissions", "cursor": "--force",
                    "grok": "--always-approve",
                    "codex": "--dangerously-bypass-approvals-and-sandbox"}


def _flags_text(name: str, cfg: dict) -> str:
    if custom.is_custom(name, cfg):
        return "the command you set in config.toml"
    if isinstance(config.agent_settings(cfg, name).get("flags"), list):
        return "the flags you set in config.toml"
    return PERMISSION_FLAGS.get(name, "its headless flags")


def confirm_unattended(cfg: dict, agent_name: str, yes: bool) -> None:
    """Print the warning and ask, once per machine. The answer is kept as accepted_unattended = true in
    config.toml. --yes skips the question (service setups) and is remembered the same way.
    Asks again when a custom agent's command has changed."""
    changed = agent_cmd.command_changed(cfg, agent_name)
    if cfg.get("accepted_unattended") is True and not changed:
        return
    if changed and cfg.get("accepted_unattended") is True:
        say("The agent's command changed. Confirm unattended work again.")
    say(UNATTENDED_WARNING.format(agent=agent_name, flags=_flags_text(agent_name, cfg), work=config.work_dir()))
    if not yes:
        try:
            agreed = typer.confirm("Run agents this way on this machine?", default=False)
        except click.exceptions.Abort:
            agreed = False
        if not agreed:
            fail("Not confirmed; nothing was run. Run the command again and answer yes, or pass --yes.")
    config.update(accepted_unattended=True)
    cfg["accepted_unattended"] = True
    if custom.is_custom(agent_name, cfg):
        try:
            agent_cmd._remember_command(cfg, agent_name, custom.settings_of(agent_name, cfg))
        except custom.CustomError:
            pass
    say("Confirmed. trun will not ask again on this machine (accepted_unattended = true in "
        + str(config.config_path()) + ").")


# --- login, logout, github, agent ----------------------------------------------------------------------------

@app.command()
def login(server: str = typer.Argument(..., help="The ticket-runner server, e.g. https://tickets.example.com"),
          machine: str = typer.Option("", help="This machine's name (default: the host name)."),
          no_browser: bool = typer.Option(False, "--no-browser", help="Only print the address to open.")) -> None:
    """Sign in with the device flow: approve the code in the browser, and trun keeps an API token for this machine."""
    server = normalise_server(server)
    problem = server_url_problem(server)
    if problem:
        fail(problem)
    api = Api(server)
    try:
        start = api.device_start(machine or machine_name())
    except ApiError as e:
        _api_error(e)
    url = str(start.get("verification_url") or server + "/device")
    code = str(start.get("user_code") or "")
    say(f"Open {url} and enter the code {code}" + (" (opening your browser)" if not no_browser else ""))
    if not no_browser:
        try:
            webbrowser.open(url + ("&" if "?" in url else "?") + "code=" + code)
        except Exception:  # noqa: BLE001 - no browser is fine
            pass
    interval = max(1.0, float(start.get("interval") or 5))
    deadline = time.time() + float(start.get("expires_in") or 600)
    while time.time() < deadline:
        _sleep(interval)
        try:
            result = api.device_token(str(start["device_code"]))
        except ApiError as e:
            _api_error(e)
        status = result.get("status")
        if status == "ok":
            where = config.store_token(server, str(result["token"]))
            previous = str(config.load().get("server") or "")
            values: dict[str, Any] = {"server": server, "token_id": int(result.get("token_id") or 0) or None}
            if previous and previous != server:
                values["auto_update"] = "ask"
            config.update(**values)
            user = result.get("user") or {}
            say(f"Signed in to {server} as {user.get('login') or '?'}. The API token is in "
                + ("your OS keychain." if where == "keychain" else f"{where} (mode 0600; no keychain was available)."))
            return
        if status == "expired":
            fail("The code expired. Run `trun login` again.")
    fail("The code expired. Run `trun login` again.")


@app.command()
def logout() -> None:
    """Forget this machine's API token (and revoke it on the server when possible)."""
    cfg = config.load()
    server = str(cfg.get("server") or "")
    if not server:
        fail("Not signed in.")
    token = config.read_token(server)
    token_id = int(cfg.get("token_id") or 0)
    if token and token_id:
        try:
            Api(server, token).revoke_token(token_id)
            say("Revoked the token on the server.")
        except ApiError as e:
            say(f"Could not revoke it on the server ({e.message}); revoke it on your Profile page.")
    removed = config.delete_token(server)
    config.update(token_id=None)
    say("Signed out on this machine." if removed else "There was no token stored on this machine.")


@app.command()
def github(yes: bool = typer.Option(False, "--yes", "-y", help="Run `gh auth setup-git` without asking.")) -> None:
    """Check the GitHub CLI: installed, signed in, and set up as git's credential helper. trun never reads or
    uploads the token itself. Jobs get a short-lived App token from the server when it may write, else
    `gh auth token` as GH_TOKEN, only on this machine."""
    if gh.gh_bin() is None:
        fail("The GitHub CLI `gh` is not installed. Install it from https://cli.github.com, then run `gh auth login`.")
    ok, message = gh.auth_status()
    if not ok:
        fail("`gh` is not signed in:\n" + message + "\nRun `gh auth login`, then `trun github` again.")
    who = gh.login()
    say(f"GitHub: signed in as {who or '(login could not be read)'} through gh.")
    say("Agents on this machine open, review and merge pull requests as this account.")
    if yes or typer.confirm("Run `gh auth setup-git`, so plain git over https uses gh's login?", default=True):
        done, out = gh.setup_git()
        say("git now uses gh's credentials." if done else "gh auth setup-git failed: " + out)


@agent_cmd.agent_app.command("use", hidden=True)
def agent(name: str = typer.Argument(..., help="claude, grok or codex, or a custom agent name"),
          bin: str = typer.Option("", "--bin", help="The agent's binary, when it is not on PATH."),
          model: Optional[str] = typer.Option(None, "--model", help="Model for implement and draft jobs (`--model \"\"` clears)."),
          review_model: Optional[str] = typer.Option(None, "--review-model",
                                                     help="Model for review jobs only; falls back to --model (`\"\"` clears)."),
          show: bool = typer.Option(False, "--show", help="Print how trun starts it."),
          list_models: bool = typer.Option(False, "--list-models", help="List models (Grok Build) and exit."),
          yes: bool = typer.Option(False, "--yes", "-y", help="Accept the unattended-permissions warning without asking.")) -> None:
    """Choose the coding agent trun runs on this machine. The first time, trun explains that the agent runs with
    its permission prompts off, and asks you to confirm."""
    if custom.is_custom(name):
        agent_cmd.choose_custom(name, yes)
        return
    if name not in config.AGENTS:
        fail("The agent must be one of: " + ", ".join(config.OFFERED_AGENTS)
             + ", or a custom agent added with `trun agent add`.")
    a = adapters.adapter(name)
    if bin and not (Path(bin).expanduser().is_file() and os.access(Path(bin).expanduser(), os.X_OK)):
        fail(f"{bin} is not an executable file.")
    found = a.find_bin(str(Path(bin).expanduser()) if bin else "")
    if found is None:
        fail(f"`{'` or `'.join(a.bins)}` was not found on PATH. Install it, or pass --bin /path/to/it.")
    if list_models:
        if name == "grok" or (found and adapters.is_grok_program(found)):
            subprocess.run([found, "models"], check=False)
            return
        if name != "cursor":
            fail("--list-models is only for Grok Build.")
        subprocess.run([found, "--list-models"], check=False)
        return
    cfg = config.load()
    s = config.agent_settings(cfg, name)
    args = [str(x) for x in s.get("args") or []]
    for label, value in (("model", model), ("review_model", review_model)):
        if value is not None and value and config.args_has_model_flag(args):
            fail(f"args already sets a model; remove --model (or -m) from args in {config.config_path()} before "
                 f"using --{label.replace('_', '-')}.")
    confirm_unattended(cfg, name, yes)
    updates: dict[str, Any] = {"bin": str(Path(bin).expanduser()) if bin else None}
    if model is not None:
        updates["model"] = model if model else None
    if review_model is not None:
        updates["review_model"] = review_model if review_model else None
    cfg = config.set_agent_setting(name, **updates)
    cfg["agent"] = name
    config.save(cfg)
    say(f"Agent: {name} ({found}).")
    if name == "cursor":
        say(config.CURSOR_MOVE_NOTE)
    if show:
        s = config.agent_settings(cfg, name)
        flags = s.get("flags")
        normal = config.agent_extra_args(s, "implement")
        review = config.agent_extra_args(s, "review")
        shown = adapters.runtime_adapter(name, found)
        say("Runs as: " + " ".join(shown.argv(found, "<brief>", flags, normal)))
        if review != normal:
            say("Reviews run as: " + " ".join(shown.argv(found, "<brief>", flags, review)))
        say("Flags checked against: " + shown.verified)


@app.command()
def can(abilities: Optional[List[str]] = typer.Argument(None, help="browser, desktop and/or mobile."),
        none: bool = typer.Option(False, "--none", help="This agent can do none of them."),
        auto: bool = typer.Option(False, "--auto", help="Find a browser by itself at start (forget a previous choice).")) -> None:
    """Say what the agent on this machine can do for a hands-on review test. A ticket can need a browser, a
    desktop app or a mobile simulator to be tested; its review goes only to a machine that can. Without
    arguments, show the current answer and whether it was found by itself or set here. Desktop and mobile stay
    manual: set the whole list. `--auto` goes back to finding a browser at start."""
    cfg = config.load()
    if sum(bool(x) for x in (none, auto, bool(abilities))) > 1:
        fail("Pass abilities, --none or --auto, one of them.")
    if auto:
        cfg.pop("can", None)
        config.save(cfg)
        say("This agent finds a browser by itself when trun starts.")
        return
    if not none and not abilities:
        current, source, found = _resolve_can(cfg)
        origin = "set by you" if source == "set" else ("found by itself" + (f": {found}" if found else ""))
        say("This agent can: " + (", ".join(current) if current else "none of " + ", ".join(config.ABILITIES))
            + f" ({origin}).")
        for name, what in config.ABILITIES.items():
            say(f"  {name}: {what}")
        return
    chosen = [a.strip().lower() for item in (abilities or []) for a in item.split(",") if a.strip()]
    unknown = sorted(set(chosen) - set(config.ABILITIES))
    if unknown:
        fail("Unknown: " + ", ".join(unknown) + ". Choose from " + ", ".join(config.ABILITIES) + ".")
    cfg["can"] = [name for name in config.ABILITIES if name in chosen]
    config.save(cfg)
    if cfg["can"]:
        say("This agent can: " + ", ".join(cfg["can"]) + ". Make sure it really can: a review that needs one of these "
            "is given to it, and the brief tells it not to skip the test.")
    else:
        say("This agent can do none of them: reviews whose ticket needs a browser, desktop or mobile test go elsewhere.")


@app.command("git-identity")
def git_identity(name: str = typer.Option("", "--name", help="The name on the commits."),
                 email: str = typer.Option("", "--email", help="The email on the commits. Public in a public repository.")) -> None:
    """Say who the commits of jobs on this machine are by. Kept in config.toml; your git settings are not changed.
    Without options, show the identity in use and where it comes from."""
    if not name and not email:
        try:
            who = identity.current()
        except identity.IdentityError as e:
            fail(str(e))
        say(f"Commits are by {who.name} <{who.email}> (from {who.source}).")
        say(identity.PUBLIC_NOTE)
        return
    saved = config.load().get("git_identity")
    saved = saved if isinstance(saved, dict) else {}
    name, email = name or str(saved.get("name") or ""), email or str(saved.get("email") or "")
    if not name or not email:
        fail("Pass both:\n  " + identity.FIX)
    try:
        who = identity.checked(name, email, str(config.config_path()))
    except identity.IdentityError as e:
        fail(str(e))
    config.update(git_identity={"name": who.name, "email": who.email})
    say(f"Commits of jobs on this machine are by {who.name} <{who.email}>. Saved in {who.source}. "
        "A running `trun work` uses it after a restart.")
    say(identity.PUBLIC_NOTE)


# --- work and next -------------------------------------------------------------------------------------------

def merges_only(kinds: list[str] | None) -> list[str]:
    """The job kinds to ask for while the token budget is reached: merges only (they run no agent), if this
    trun takes merges at all."""
    return ["merge"] if kinds is None or "merge" in kinds else []


def _kinds(tickets_only: bool, reviews_only: bool) -> list[str] | None:
    if tickets_only and reviews_only:
        fail("Choose --tickets-only or --reviews-only, not both.")
    if tickets_only:
        return ["implement", "draft", "merge"]
    if reviews_only:
        return ["review", "merge"]
    return None


def _settings(cfg: dict, keep: bool) -> jobrun.Settings:
    name = str(cfg.get("agent") or "claude")
    if name not in config.AGENTS and not custom.is_custom(name, cfg):
        fail(f"config.toml names the agent {name!r}; use claude, grok or codex, or a custom agent (`trun agent add`).")
    if custom.is_custom(name, cfg):
        try:
            custom.settings_of(name, cfg)
        except custom.CustomError as e:
            fail(str(e))
    return _settings_named(cfg, keep, name)


def _settings_named(cfg: dict, keep: bool, name: str) -> jobrun.Settings:
    s = config.agent_settings(cfg, name)
    flags = s.get("flags")
    return jobrun.Settings(
        machine=machine_name(), agent=name, agent_bin=str(s.get("bin") or ""),
        agent_flags=[str(f) for f in flags] if isinstance(flags, list) else None,
        agent_args=[str(a) for a in s.get("args") or []],
        agent_model=str(s.get("model") or ""),
        agent_review_model=str(s.get("review_model") or ""),
        quiet_seconds=float(cfg.get("quiet_seconds") or 300), max_minutes=float(cfg.get("max_minutes") or 60), keep=keep,
        heartbeat_seconds=float(cfg.get("heartbeat_seconds") or jobrun.HEARTBEAT_SECONDS),
        log_seconds=float(cfg.get("log_seconds") or jobrun.LOG_SECONDS),
        can=config.abilities(cfg) if config.can_is_set(cfg) else [],
        sandbox=cfg,
    )


def kinds_while_limited(kinds: list[str] | None, pause: dict, settings: jobrun.Settings) -> list[str] | None:
    """Job kinds this session may still take while `settings.agent` is paused. Merge jobs always stay."""
    base = list(kinds) if kinds is not None else ["implement", "review", "draft", "merge"]
    model = settings.agent_model
    review = settings.agent_review_model or model
    kept = [k for k in base if not limits.job_blocked(pause, k, model, review)]
    if kinds is None and kept == ["implement", "review", "draft", "merge"]:
        return None
    return kept


def _resolve_can(cfg: dict) -> tuple[list[str], str, str]:
    """(can list, "set" or "found", browser server name). A person's `can` wins; otherwise ask the agent."""
    if config.can_is_set(cfg):
        return config.abilities(cfg), "set", ""
    name = str(cfg.get("agent") or "claude")
    if name not in config.AGENTS and not custom.is_custom(name, cfg):
        return [], "found", ""
    if custom.is_custom(name, cfg):
        return [], "found", ""
    s = config.agent_settings(cfg, name)
    binary = adapters.adapter(name).find_bin(str(s.get("bin") or ""))
    if binary is None:
        return [], "found", ""
    runtime = adapters.runtime_adapter(name, binary)
    found = adapters.detect_browser(name, binary, env={**gh.job_env(), **runtime.env()})
    return (["browser"] if found else []), "found", found


def browser_start_line(can: list[str], found: str = "") -> str:
    if "browser" in can:
        return f"Browser tests: yes (found {found})." if found else "Browser tests: yes."
    return ('Browser tests: no. Reviews that need a browser go to someone else. Add a browser tool to your agent '
            'and start trun again, or run "trun can browser" if it already has one.')


def _job_models(settings: jobrun.Settings) -> dict[str, str]:
    """Configured models to send with POST /api/jobs/next, so the board can show them while the job runs."""
    cfg = {"args": settings.agent_args, "model": settings.agent_model, "review_model": settings.agent_review_model}
    out: dict[str, str] = {}
    model = config.model_for_job(cfg, "implement")
    review = config.model_for_job(cfg, "review")
    if model:
        out["model"] = model
    if review:
        out["review_model"] = review
    return out


def _work_project(api: Api, hint: Optional[str]) -> dict:
    try:
        projects = api.projects()
    except ApiError as e:
        _api_error(e)
    return choose_work_project(projects, hint)


def _merges_without_identity(api: Api, settings: jobrun.Settings, project_id: int, once: bool, why: str) -> None:
    """No identity: run the merge jobs that wait now (they make no local commit), then stop with an error."""
    say("Only merge jobs can run without a name and email for commits.")
    while True:
        try:
            job = api.next_job(settings.machine, settings.agent, ["merge"], project_id)
        except ApiError as e:
            say(f"Could not ask for a job: {e.message}")
            break
        if job is None:
            break
        runner = jobrun.JobRunner(api, job, settings, threading.Event(), say)
        runner.run()
        if runner.update_required is not None:
            raise runner.update_required
        # A job given back would be offered again at once. A failed merge is counted by the server.
        if once or not runner.outcome.startswith("merge") or runner.outcome.startswith("merge report failed"):
            break
    fail(why)


@app.command()
def work(project: Optional[str] = typer.Option(None, "--project", help="Only this project (id, slug or name)."),
         tickets_only: bool = typer.Option(False, "--tickets-only", help="Implementations (and merges), no reviews."),
         reviews_only: bool = typer.Option(False, "--reviews-only", help="Reviews (and merges), no implementations."),
         at_a_time: Optional[int] = typer.Option(None, "--at-a-time", min=1, max=8, help="Jobs in parallel (default: config, 1)."),
         once: bool = typer.Option(False, "--once", help="Take one job (or none), finish it and exit."),
         keep: bool = typer.Option(False, "--keep", help="Keep each job's workspace (for debugging)."),
         yes: bool = typer.Option(False, "--yes", "-y", help="Accept the unattended-permissions warning without asking "
                                                              "(for a service)."),
         ignore_limit: bool = typer.Option(False, "--ignore-limit",
                                           help="Try a job now even if this agent's usage limit is paused.")) -> None:
    """Take jobs one after another and run your agent on them, until Ctrl-C. The first time on a machine, trun
    explains that the agent runs with its permission prompts off, and asks you to confirm."""
    cfg = config.load()
    api = api_from_config(cfg)
    settings = _settings(cfg, keep)
    try:
        binary = adapters.adapter(settings.agent).find_bin(settings.agent_bin)
    except (ValueError, custom.CustomError) as e:
        fail(str(e))
    if binary is None:
        fail(f"The agent `{settings.agent}` is not installed here. Install it or run `trun agent …`.")
    if gh.gh_bin() is None:
        fail("The GitHub CLI `gh` is not installed. See `trun github`.")
    confirm_unattended(cfg, settings.agent, yes)
    _require_signed_in(settings.agent, binary)
    if settings.agent == "cursor":
        say(config.CURSOR_MOVE_NOTE)
    program_id = adapters.program_stamp(binary)
    try:
        sandbox.ensure_ready(cfg, unattended=True)
    except sandbox.SandboxError as e:
        fail(str(e))
    for run_id, entry in config.runs().items():
        if entry.get("mode") == "interactive" and jobrun.lease_ended(entry) and entry.get("server") == api.server:
            _send_ended_usage(api, run_id, entry)
    jobrun.clear_dead_runs(say)
    warm.remove_abandoned()
    try:
        projects = api.projects()
    except ApiError as e:
        _api_error(e)
    work_project = choose_work_project(projects, project)
    project_id = int(work_project.get("id") or 0)
    kinds = _kinds(tickets_only, reviews_only)
    try:
        settings.identity = identity.find(cfg, str(work_project.get("github_repo") or ""))
    except identity.IdentityError as e:
        _merges_without_identity(api, settings, project_id, once, str(e))
    settings.can, can_source, browser_found = _resolve_can(cfg)
    parallel = int(at_a_time or cfg.get("at_a_time") or 1)
    stop = threading.Event()
    previous = {}

    def on_signal(signum: int, _frame: Any) -> None:
        if not stop.is_set():
            say("\nStopping: no new jobs; giving back the running ones and cleaning up …")
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[sig] = signal.signal(sig, on_signal)
        except ValueError:  # not the main thread (tests)
            pass
    pool = None if keep else warm.Pool(jobrun.close_kept)  # --keep: each job's own folder, for debugging
    running: list[threading.Thread] = []
    jobs_running: list[tuple[threading.Thread, jobrun.JobRunner]] = []
    claimed = 0
    pending_update: UpdateRequired | None = None
    early_failures = 0
    backoff = BACKOFF_START
    budget_said = False  # the "budget reached" line is printed once per pause, not at every re-check
    switched_said = False  # the when_limited switch line, once per pause
    pause_said = False  # this session's own "limit is reached" line; another session still prints its own
    slug = project_slug(str(work_project.get("name") or ""))
    model_bit = config.work_model_bit(config.agent_settings(cfg, settings.agent))
    say(f"trun work: {settings.agent}{model_bit} on {settings.machine}, project {work_project.get('name')} ({slug}), "
        f"{parallel} at a time, server {api.server}. Ctrl-C stops.")
    if custom.usage_unavailable(settings.agent, cfg):
        say(custom.WEEKLY_LIMIT_NOTE)
    say(browser_start_line(settings.can, browser_found if can_source == "found" else ""))
    say(sandbox.start_line(cfg))
    for line in sandbox.start_warnings(cfg):
        say(line)
    say(gh.held_back_line())
    if settings.identity is not None:
        say(f"Commits by: {settings.identity.name} (from {settings.identity.source}).")
    try:
        while not stop.is_set():
            still: list[tuple[threading.Thread, jobrun.JobRunner]] = []
            for thread, runner in jobs_running:
                if thread.is_alive():
                    still.append((thread, runner))
                    continue
                if runner.update_required is not None:
                    pending_update = runner.update_required
                if runner.usage_limit is not None:
                    early_failures = 0
                elif runner.did_work or runner.reported.is_set():
                    early_failures = 0
                    limits.clear(runner.settings.agent)
                elif runner.early_failure == "machine":
                    say(runner.outcome.split("released: ", 1)[-1] if runner.outcome else
                        "The agent failed on this machine before doing any work.")
                    say("Stopped taking jobs.")
                    stop.set()
                elif runner.early_failure:
                    early_failures += 1
                    if early_failures >= 3:
                        say("Paused: the agent failed 3 times in a row before doing any work. "
                            + (runner.outcome.split("released: ", 1)[-1] if runner.outcome else ""))
                        stop.set()
            jobs_running = still
            running = [t for t, _ in jobs_running]
            if pending_update is not None and not running:
                raise pending_update
            if stop.is_set():
                break
            binary_now = adapters.adapter(settings.agent).find_bin(settings.agent_bin)
            if binary_now is None:
                say(f"The agent `{settings.agent}` is not installed here. Stopped taking jobs.")
                stop.set()
                break
            stamp_now = adapters.program_stamp(binary_now)
            if stamp_now != program_id:
                program_id = stamp_now
                signed, message = adapters.check_signed_in(settings.agent, binary_now)
                if signed is False:
                    say(message)
                    say("Stopped taking jobs.")
                    stop.set()
                    break
                if signed is None:
                    say(message + " Continuing.")
            if once and claimed:
                if not running:
                    if pending_update is not None:
                        raise pending_update
                    break
                _wait(stop, 0.5)
                continue
            if len(running) >= parallel:
                _wait(stop, 1.0)
                continue
            skips = jobrun.skipped_projects()
            blocking = {p: v for p, v in skips.items() if p == project_id}
            if blocking:
                wait = min(float(v["until"]) for v in blocking.values()) - time.time()
                say(f"Skipping project(s) {', '.join(map(str, blocking))}: {next(iter(blocking.values()))['reason']} "
                    f"Trying again in {int(wait // 60) + 1} min.")
                if once:
                    break
                _wait(stop, max(1.0, min(wait, BACKOFF_MAX)))
                continue
            # The agent's own usage limit: wait (or switch, when when_limited names another agent), take merges,
            # and keep pinging so the board shows the wait. --ignore-limit tries now.
            pause = None if ignore_limit else limits.current(settings.agent, _now())
            retrying = bool(pause) and limits.ready_to_retry(settings.agent, _now())
            paused = pause is not None and not retrying
            if not paused:
                switched_said = False
                pause_said = False
            run_settings = settings
            ask_base = kinds
            limit_until = ""
            switched = False
            if paused and pause is not None:
                alt = str(cfg.get("when_limited") or "wait").strip()
                if alt and alt != "wait" and alt != settings.agent and (
                        alt in config.AGENTS or custom.is_custom(alt, cfg)):
                    alt_bin = adapters.adapter(alt).find_bin(str(config.agent_settings(cfg, alt).get("bin") or ""))
                    alt_pause = limits.current(alt, _now()) if alt_bin is not None else None
                    alt_waiting = alt_pause is not None and not limits.ready_to_retry(alt, _now())
                    if alt_bin is not None and not alt_waiting:
                        if not switched_said:
                            say(limits.status_line(settings.agent, pause, _now())
                                + f" Using {alt} until then.")
                            switched_said = True
                        run_settings = _settings_named(cfg, keep, alt)
                        run_settings.can = settings.can
                        run_settings.identity = settings.identity
                        switched = True
                        paused = False
                if paused:
                    if not pause_said:
                        say(limits.reached_message(settings.agent, pause, _now()))
                        pause_said = True
                    ask_base = kinds_while_limited(kinds, pause, settings)
                    if ask_base == [] or ask_base == merges_only(kinds) or (
                            kinds is None and ask_base == ["merge"]):
                        limit_until = limits.until_iso(pause)
            # The token budget, before every job: once it is reached, take no job that runs an agent until it
            # resets (or is raised). Merge jobs use no tokens, so they still run. Running jobs are not touched:
            # the budget is soft.
            budget = read_budget(api, project_id)
            over = bool(budget and budget.get("exceeded"))
            if over and not budget_said:
                say(budget_message(budget or {}) + ". Only merges until then.")
                budget_said = True
            if not over:
                budget_said = False
            ask = merges_only(ask_base) if over else ask_base
            try:
                job = api.next_job(run_settings.machine, run_settings.agent, ask, project_id, can=run_settings.can,
                                   usage_limit_until=limit_until, **_job_models(run_settings)) \
                    if ask != [] else None
            except BudgetReached as e:  # the server's own check (another machine spent the rest meanwhile)
                if not budget_said:
                    say(budget_message(e.budget) + ". Only merges until then.")
                    budget_said = True
                over, budget = True, e.budget
                try:
                    job = api.next_job(run_settings.machine, run_settings.agent, merges_only(ask_base), project_id,
                                       usage_limit_until=limit_until, **_job_models(run_settings)) \
                        if merges_only(ask_base) != [] else None
                except (BudgetReached, ApiError):
                    job = None
            except ApiError as e:
                if e.status in (401, 403):
                    fail(e.message)
                say(f"Could not ask for a job: {e.message}")
                if once:
                    break
                _wait(stop, backoff)
                backoff = min(backoff * 2, BACKOFF_MAX)
                continue
            if job is None and (over or (paused and not switched)):
                if once:
                    if not running:
                        if paused and not over:
                            say("No merge job right now.")
                        break
                    _wait(stop, 1.0)
                    continue
                wait_for = (limits.wait_seconds(pause, _now()) if paused and pause is not None and not over
                            else min(budget_pause(budget or {}, _now()), BACKOFF_MAX) if over
                            else backoff)
                _wait(stop, wait_for)
                continue
            if job is None:
                if once:
                    if not running:
                        say("No job right now.")
                        break
                    _wait(stop, 1.0)
                    continue
                _wait(stop, backoff)
                backoff = min(backoff * 2, BACKOFF_MAX)
                continue
            backoff = BACKOFF_START
            claimed += 1
            runner = jobrun.JobRunner(api, job, run_settings, stop, say, pool)
            thread = threading.Thread(target=runner.run, name="job-" + jobrun.job_key(job), daemon=False)
            thread.start()
            running.append(thread)
            jobs_running.append((thread, runner))
    except UpdateRequired:
        # No new job on this version. The running ones finish (their calls are still accepted), then main()
        # updates trun and starts `trun work` again.
        running = [t for t in running if t.is_alive()]
        if running:
            say(f"The server needs a newer trun: finishing the {len(running)} running job(s) first, then updating.")
        raise
    finally:
        for t in running:
            t.join()
        if pool is not None:
            pool.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    say("trun work stopped.")


@app.command("next")
def next_job(project: Optional[str] = typer.Option(None, "--project", help="Only this project (id, slug or name)."),
             tickets_only: bool = typer.Option(False, "--tickets-only"),
             reviews_only: bool = typer.Option(False, "--reviews-only")) -> None:
    """Interactive: take one job, prepare its workspace like `trun work`, print the path and the brief, and exit.
    Your own agent session does the work and finishes with `trun report …`."""
    cfg = config.load()
    api = api_from_config(cfg)
    settings = _settings(cfg, keep=True)
    kinds = _kinds(tickets_only, reviews_only)
    try:
        sandbox.ensure_ready(cfg)
    except sandbox.SandboxError as e:
        fail(str(e))
    work_project = _work_project(api, project)
    project_id = int(work_project.get("id") or 0)
    no_identity = ""
    try:
        settings.identity = identity.find(cfg, str(work_project.get("github_repo") or ""))
    except identity.IdentityError as e:
        no_identity = str(e)
        kinds = ["merge"]  # merges make no local commit
    if not no_identity:
        settings.can, _, _ = _resolve_can(cfg)
        budget = read_budget(api, project_id)
        if budget and budget.get("exceeded"):
            fail(budget_message(budget), EXIT_BUDGET)
    try:
        job = api.next_job(settings.machine, settings.agent, kinds, project_id, interactive=True,
                           can=settings.can, **_job_models(settings))
    except BudgetReached as e:
        fail(budget_message(e.budget), EXIT_BUDGET)
    except ApiError as e:
        _api_error(e)
    if job is None:
        if no_identity:
            fail(no_identity)
        say("No job right now.")
        return
    key = jobrun.job_key(job)
    if job["kind"] == "merge":
        runner = jobrun.JobRunner(api, job, settings, threading.Event(), say)
        runner.run()
        return
    ws = Workspace.create(key)
    github = jobrun.JobToken(settings.identity)
    try:
        github.start(api, job, ws, say)
        jobrun.arm_job_scrubbing(api, github.env(ws, job))
    except (gh.GhError, ApiError) as e:
        ws.drop_gh()
        ws.remove()
        try:
            api.release(str(job["run_id"]), str(e))
        except ApiError:
            pass
        fail(str(e))
    try:
        prepared = jobrun.prepare(api, job, ws, github.token, say, env=github.env(ws, job),
                                  agent=settings.agent, sandbox_cfg=cfg)
    except jobrun.Released as e:
        ws.drop_gh()
        ws.remove()
        fail("Released the job: " + str(e))
    note = github.brief_note(ws)
    if settings.identity is not None:
        note += ("\n\n## Commit author\n\nRun these lines before you commit, in every shell that commits. They are the "
                 "author this machine's owner chose:\n\n```sh\n" + "\n".join(settings.identity.exports()) + "\n```\n")
    if note:
        ws.brief.write_text(ws.brief.read_text(encoding="utf-8") + note, encoding="utf-8")
    author = {"git_identity": settings.identity.entry() if settings.identity else None,
              "start_commit": prepared.start_commit}
    jobrun.write_json(ws.root / "trun.json", {**author, "run_id": job["run_id"], "pid": 0, "mode": "interactive",
                                              "server": api.server, "key": key, "kind": job["kind"],
                                              "github_token_expires": github.expires})
    config.put_run(str(job["run_id"]), {
        **author, "mode": "interactive", "server": api.server, "key": key, "kind": job["kind"], "workspace": str(ws.root),
        "project_id": int((job.get("project") or {}).get("id") or 0), "started_at": time.time(),
        "lease_expires_at": str(job.get("lease_expires_at") or ""), "agent": settings.agent, "config": prepared.cfg,
        "github_token_expires": github.expires, "run_id": str(job["run_id"]), "claude_session": current_session(),
    })
    _note_shared_sessions(str(job["run_id"]))
    say(ws.brief.read_text(encoding="utf-8"))
    say("\n" + "-" * 72)
    say(f"Job {key} ({job['kind']}). Workspace: {ws.repo}")
    say(f"Brief: {ws.brief}")
    say(f"The lease runs to {job.get('lease_expires_at')}. There is no background heartbeat in this mode: run "
        f"`trun heartbeat {key}` (or any trun command for it) at least every {int(job.get('lease_seconds') or 300) // 60} "
        "minutes to keep the lease.")
    say(f"Finish with `trun report …` from inside {ws.repo}, or give it back with `trun release {key} --reason …`.")
    if github.app and github.gh_dir is not None:
        say(f"GitHub for this job: export GH_CONFIG_DIR={github.gh_dir}  (do not set GH_TOKEN).")
    if settings.identity is not None:
        say("Commit author for this job, in the shell that commits:")
        for line in settings.identity.exports():
            say("  " + line)


# --- finding the current run ----------------------------------------------------------------------------------

def _workspace_run(key: str = "") -> tuple[str, dict] | None:
    """The job of this workspace, from trun.json. Used inside a sandbox, where ~/.trun/runs.json is closed."""
    candidates: list[Path] = []
    env_ws = os.environ.get("TRUN_WORKSPACE", "")
    if env_ws:
        candidates.append(Path(env_ws))
    contained = Workspace.containing(Path.cwd())
    if contained is not None:
        candidates.append(contained.root)
    env_run = os.environ.get("TRUN_RUN_ID", "")
    for root in candidates:
        info = jobrun.read_json(root / "trun.json")
        if not isinstance(info, dict) or not info.get("run_id"):
            continue
        run_id = str(info["run_id"])
        if key and key not in (run_id, str(info.get("key") or "")):
            continue
        if env_run and env_run != run_id and not key:
            continue
        return run_id, {**info, "workspace": str(root)}
    return None


def find_run(key: str = "") -> tuple[str, dict]:
    """(run_id, entry) of the run this command is about: --key (ticket key or run id), $TRUN_RUN_ID, the
    workspace the current folder is in, or the only open run."""
    found = _workspace_run(key)
    if found is not None:
        run_id, info = found
        if info.get("mode") == "interactive":  # trun.json has no start time, session or cleanup commands
            info = {**info, **config.runs().get(run_id, {})}
        return run_id, info
    runs = config.runs()
    if key:
        for run_id, entry in runs.items():
            if key in (run_id, entry.get("key")):
                return run_id, entry
        fail(f"No open trun run for {key}. `trun status` lists them.")
    env_run = os.environ.get("TRUN_RUN_ID", "")
    if env_run:
        if env_run in runs:
            return env_run, runs[env_run]
        ws_root = os.environ.get("TRUN_WORKSPACE", "")
        info = jobrun.read_json(Path(ws_root) / "trun.json") if ws_root else None
        if isinstance(info, dict) and info.get("run_id") == env_run:
            return env_run, {**info, "workspace": ws_root}
    ws = Workspace.containing(Path.cwd())
    if ws is not None:
        info = jobrun.read_json(ws.root / "trun.json")
        if isinstance(info, dict) and info.get("run_id"):
            run_id = str(info["run_id"])
            return run_id, runs.get(run_id) or {**info, "workspace": str(ws.root)}
    if len(runs) == 1:
        return next(iter(runs.items()))
    fail("Run this inside a trun workspace, or pass --key KEY." + (" Open runs: " + ", ".join(
        str(e.get("key")) for e in runs.values()) if runs else ""))
    raise AssertionError


def api_for_run(entry: dict) -> Any:
    ws_root = Path(str(entry.get("workspace") or ""))
    if entry.get("mode") == "work" and str(entry.get("workspace") or "") and parent_alive(ws_root):
        return RelayApi(ws_root, str(entry.get("server") or ""))
    api = api_from_config(server=str(entry.get("server") or ""))
    ws_root = Path(str(entry.get("workspace") or ""))
    env = jobrun.job_env(jobrun.Workspace(ws_root) if ws_root.is_dir() else None,
                         {"run_id": str(entry.get("run_id") or "")})
    env.update(os.environ)
    jobrun.arm_job_scrubbing(api, env)
    who = identity.from_entry(entry)
    if who is not None:
        api.add_secret(who.email)
    if ws_root.is_dir():
        token = gh.read_hosts_token(ws_root / "gh")
        if token:
            api.add_secret(token)
    return api


def _keep_lease(api: Any, run_id: str, entry: dict) -> None:
    if entry.get("mode") != "interactive":
        return
    try:
        jobrun.renew_interactive(api, {**entry, "run_id": run_id})
        result = api.heartbeat(run_id)
        config.put_run(run_id, {"lease_expires_at": str(result.get("lease_expires_at") or "")})
    except ApiError as e:
        if e.status in (404, 409):
            _send_ended_usage(api, run_id, entry)


# --- the tokens of a `trun next` job ------------------------------------------------------------------------------

def _note_shared_sessions(run_id: str) -> None:
    """A job was just taken with `trun next`: note on it, and on the other open ones, which Claude Code sessions have
    more than one job, so that no job gets the tokens of another."""
    runs = config.runs()
    mine = runs[run_id]
    session = str(mine["claude_session"])
    shared: list[str] = []
    for other_id, other in runs.items():
        if other_id == run_id or other.get("mode") != "interactive":
            continue
        theirs = str(other.get("claude_session") or "")
        ended = jobrun.lease_ended(other)
        if not ended:
            shared.append(theirs)
        if ended and session and theirs == session:
            # That job was over before this one began: its part of the session stops here.
            config.put_run(other_id, {"usage_until": other.get("usage_until") or mine["started_at"]})
        else:
            config.put_run(other_id, {"shared_sessions": [*(other.get("shared_sessions") or []), session]})
    config.put_run(run_id, {"shared_sessions": shared})


def _session_usage(entry: dict, driver: str, until: float) -> dict | None:
    """What Claude Code used for this `trun next` job up to until: in its workspace, and in the session driver."""
    if entry.get("mode") != "interactive" or entry.get("agent", "claude") != "claude" or not entry.get("workspace"):
        return None
    root = Path(str(entry["workspace"]))
    since = float(entry.get("started_at") or 0)
    until = min(until, float(entry.get("usage_until") or until))
    return usage_from_transcripts([root, root / "repo"], since, until, driver if since else "",
                                  entry.get("shared_sessions") or [])


def _interactive_usage(entry: dict, usage_input: Optional[int], usage_output: Optional[int]) -> dict | None:
    """The usage to send with a report or a release, which the session that drives the job runs."""
    if usage_input is not None or usage_output is not None:
        return {"input_tokens": int(usage_input or 0), "output_tokens": int(usage_output or 0), "source": "self_reported"}
    took, here = str(entry.get("claude_session") or ""), current_session()
    # Taken in one session and reported from another: neither is known to have worked only on this job.
    driver = "" if took and here and took != here else here or took
    return _session_usage(entry, driver, time.time())


def _send_final_usage(api: Any, run_id: str, usage: dict | None) -> bool:
    """The usage of a job that ended without it. False when there is none or the server no longer takes it."""
    try:
        return api.final_usage(run_id, usage) is not None
    except (ApiError, UpdateRequired):
        return False


def _send_ended_usage(api: Any, run_id: str, entry: dict) -> None:
    """A command that is not about this job found its lease ended: send what was used until then. The session may
    have gone on with something else since."""
    now = time.time()
    until = min(now, epoch(entry.get("lease_expires_at")) or now)
    _send_final_usage(api, run_id, _session_usage(entry, str(entry.get("claude_session") or ""), until))


def _say_if_not_counted(entry: dict, counted: bool) -> None:
    if entry.get("mode") == "interactive" and not counted:
        say("The tokens of this job were not counted. Next time add --usage-input N --usage-output N to this command, "
            "or use `trun work`, which measures them.")


def _after_report(run_id: str, entry: dict, api: Any) -> None:
    """A report that went straight to the server: finish the run on this machine."""
    if isinstance(api, RelayApi):
        return  # the running trun work cleans up
    ws_root = Path(str(entry.get("workspace") or ""))
    if entry.get("mode") == "work":
        if ws_root.is_dir():
            jobrun.write_json(ws_root / "reported.json", {"run_id": run_id})
        config.drop_run(run_id)
        return
    finish_interactive(run_id, entry)


def finish_interactive(run_id: str, entry: dict) -> None:
    ws_root = Path(str(entry.get("workspace") or ""))
    if str(entry.get("workspace") or "") and ws_root.is_dir():
        ws = Workspace(ws_root)
        cfg = entry.get("config") if isinstance(entry.get("config"), dict) else None
        env = jobrun.job_env(ws, {"run_id": run_id})
        who = identity.from_entry(entry)
        if who is not None:
            env.update(who.env())
        try:
            here = Path.cwd().resolve()
            inside = here == ws_root.resolve() or ws_root.resolve() in here.parents
        except OSError:
            inside = True
        box = None
        try:
            box = jobrun._sandbox_for(ws, str(entry.get("agent") or ""), config.load())
        except Exception:  # noqa: BLE001 - cleanup still runs unsandboxed if the sandbox cannot start
            box = None
        jobrun.cleanup(ws, cfg, env, [], keep=inside, by_cwd=False, box=box)
        if inside:
            say(f"The workspace {ws_root} stays because you are in it; remove it with `rm -rf {ws_root}`.")
    config.drop_run(run_id)


def _end_job(key: str, send, usage_input: Optional[int], usage_output: Optional[int], done: str,
             ended: tuple[int, ...] = (409,)) -> None:
    """Send a report or a release, with the job's usage, and finish the run on this machine. ended: the answers that
    mean the job is over on the server."""
    run_id, entry = find_run(key)
    api = api_for_run(entry)
    usage = _interactive_usage(entry, usage_input, usage_output)
    try:
        result = send(api, run_id, entry, usage)
    except UpdateRequired as e:
        fail(selfupdate.deferred_message(selfupdate.open_jobs(), e.version))
    except ApiError as e:
        if e.status in ended and entry.get("mode") == "interactive":
            _say_if_not_counted(entry, _send_final_usage(api, run_id, usage))
            finish_interactive(run_id, entry)
        _api_error(e)
    say(str((result or {}).get("notice") or done))
    _say_if_not_counted(entry, usage is not None)
    _after_report(run_id, entry, api)


@report_app.command("done")
def report_done(pr: List[str] = typer.Option(..., "--pr", help="The pull request URL (repeat for several)."),
                test_cmd: str = typer.Option(..., "--test-cmd", help="The exact command under ## Testing."),
                test_output_file: Optional[Path] = typer.Option(None, "--test-output-file", help="The test run's output."),
                usage_input: Optional[int] = typer.Option(None, "--usage-input", min=0, help="Self-reported input tokens."),
                usage_output: Optional[int] = typer.Option(None, "--usage-output", min=0, help="Self-reported output tokens."),
                key: str = typer.Option("", "--key", help="The ticket key or run id (default: this workspace's job).")) -> None:
    """The pull request is open and the tests pass: the server checks it on GitHub and moves it to review."""
    output = ""
    if test_output_file is not None:
        try:
            output = test_output_file.read_text(encoding="utf-8", errors="replace")[-16000:]
        except OSError as e:
            fail(f"Could not read {test_output_file}: {e}")

    def send(api: Any, run_id: str, entry: dict, usage: dict | None) -> dict:
        result = api.report_done(run_id, list(pr), test_cmd, output, usage=usage)
        if entry.get("mode") == "interactive":  # under `trun work`, the running trun prints it
            warning = identity.other_authors_warning(Path(str(entry.get("workspace") or "")) / "repo",
                                                     str(entry.get("key") or ""), str(entry.get("start_commit") or ""),
                                                     identity.from_entry(entry))
            if warning:
                typer.echo(warning, err=True)
        return result

    _end_job(key, send, usage_input, usage_output, "Reported.")


def _read_optional_file(path: Optional[Path], what: str) -> str:
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        fail(f"Could not read {what} {path}: {e}")
        return ""


@report_app.command("need-help")
def report_need_help(note: str = typer.Option(..., "--note", help="The specific question or blocker."),
                     steps: str = typer.Option("", "--steps", help="The recommended fix: one blocking sentence, then numbered steps."),
                     steps_file: Optional[Path] = typer.Option(None, "--steps-file", help="Read --steps from a file."),
                     reply: str = typer.Option("", "--reply", help="Suggested text when a person moves the ticket back to to-do."),
                     reply_file: Optional[Path] = typer.Option(None, "--reply-file", help="Read --reply from a file."),
                     needs_person: bool = typer.Option(False, "--needs-person", help="Only a person can do the next step: the ticket waits now."),
                     usage_input: Optional[int] = typer.Option(None, "--usage-input", min=0),
                     usage_output: Optional[int] = typer.Option(None, "--usage-output", min=0),
                     key: str = typer.Option("", "--key")) -> None:
    """Stuck: report the blocker. The ticket waits for a person after the last try, or at once with --needs-person."""
    if steps_file is not None:
        steps = _read_optional_file(steps_file, "the steps file")
    if reply_file is not None:
        reply = _read_optional_file(reply_file, "the reply file")
    _end_job(key, lambda api, run_id, entry, usage: api.report_need_help(
        run_id, note, usage=usage, steps=steps, reply=reply, needs_person=needs_person),
        usage_input, usage_output, "Reported.")


@report_app.command("review")
def report_review(approved: bool = typer.Option(False, "--approved", help="You approved the pull request on GitHub."),
                  changes_requested: bool = typer.Option(False, "--changes-requested", help="You requested changes."),
                  commented_approve: bool = typer.Option(False, "--commented-approve",
                                                         help="Single-member project: your comment review says approved."),
                  merged: bool = typer.Option(False, "--merged", help="You also merged it."),
                  note: str = typer.Option("", "--note"),
                  usage_input: Optional[int] = typer.Option(None, "--usage-input", min=0),
                  usage_output: Optional[int] = typer.Option(None, "--usage-output", min=0),
                  key: str = typer.Option("", "--key")) -> None:
    """The review's result, as posted on GitHub (the server checks it there)."""
    chosen = [o for o, on in (("approved", approved), ("changes_requested", changes_requested),
                              ("commented_approve", commented_approve)) if on]
    if len(chosen) != 1:
        fail("Pass exactly one of --approved, --changes-requested, --commented-approve.")
    _end_job(key, lambda api, run_id, entry, usage: api.report_review(run_id, chosen[0], merged, note, usage=usage),
             usage_input, usage_output, "Reported.")


@report_app.command("draft")
def report_draft(answer_file: Path = typer.Option(..., "--answer-file", help="The JSON answer."),
                 usage_input: Optional[int] = typer.Option(None, "--usage-input", min=0),
                 usage_output: Optional[int] = typer.Option(None, "--usage-output", min=0),
                 key: str = typer.Option("", "--key")) -> None:
    """A requirement draft's answer."""
    try:
        text = answer_file.read_text(encoding="utf-8")
    except OSError as e:
        fail(f"Could not read {answer_file}: {e}")
    try:
        answer: Any = json.loads(text)
    except ValueError:
        answer = text
    _end_job(key, lambda api, run_id, entry, usage: api.report_draft(run_id, answer, usage=usage),
             usage_input, usage_output, "Reported.")


@app.command()
def heartbeat(key: str = typer.Argument("", help="The ticket key or run id (default: this workspace's job).")) -> None:
    """Keep the lease of an interactive (`trun next`) job."""
    run_id, entry = find_run(key)
    api = api_for_run(entry)
    try:
        jobrun.renew_interactive(api, {**entry, "run_id": run_id})
        result = api.heartbeat(run_id)
    except UpdateRequired as e:
        fail(selfupdate.deferred_message(selfupdate.open_jobs(), e.version))
    except ApiError as e:
        if e.status in (404, 409) and entry.get("mode") == "interactive":
            _send_final_usage(api, run_id, _interactive_usage(entry, None, None))
            finish_interactive(run_id, entry)
        _api_error(e)
    config.put_run(run_id, {"lease_expires_at": str(result.get("lease_expires_at") or "")})
    say(str(result.get("notice") or f"Lease extended to {result.get('lease_expires_at')}."))


@app.command()
def release(key: str = typer.Argument("", help="The ticket key or run id (default: this workspace's job)."),
            reason: str = typer.Option(..., "--reason", help="Why (the next agent reads it)."),
            usage_input: Optional[int] = typer.Option(None, "--usage-input", min=0, help="Self-reported input tokens."),
            usage_output: Optional[int] = typer.Option(None, "--usage-output", min=0, help="Self-reported output tokens.")) -> None:
    """Give a job back: the ticket returns to the queue with its branch and pull request."""
    _end_job(key, lambda api, run_id, entry, usage: api.release(run_id, reason, usage=usage),
             usage_input, usage_output, "Released.", ended=(404, 409))


def _require_signed_in(agent: str, binary: str) -> None:
    signed, message = adapters.check_signed_in(agent, binary)
    if signed is False:
        fail(message)
    if signed is None:
        say(message + " Continuing.")


def _agent_status_line(cfg: dict) -> str:
    name = str(cfg.get("agent") or "claude")
    if name not in config.AGENTS and not custom.is_custom(name, cfg):
        return f"Agent: {name} (unknown)."
    settings = config.agent_settings(cfg, name)
    try:
        binary = adapters.adapter(name).find_bin(str(settings.get("bin") or ""))
    except (ValueError, custom.CustomError) as e:
        return f"Agent: {name} ({e})."
    if binary is None:
        return f"Agent: {name} is not installed."
    version = adapters.program_version(binary) or "version unknown"
    signed, message = adapters.check_signed_in(name, binary)
    if signed is True:
        state = "signed in"
    elif signed is False:
        state = "not signed in"
    else:
        state = "sign-in unknown"
    return f"Agent: {name} ({binary}, {version}), {state}."


@app.command()
def status() -> None:
    """The agent on this machine, then open runs: their lease, workspace and last log lines."""
    runs = config.runs()
    cfg = config.load()
    say(_agent_status_line(cfg))
    try:
        say(f"Commits by: {identity.current(cfg).name}.")
    except identity.IdentityError as e:
        say(str(e))
    pause = limits.current(str(cfg.get("agent") or "claude"))
    if pause:
        say(limits.status_line(str(cfg.get("agent") or "claude"), pause))
    if str(cfg.get("agent") or "") == "cursor":
        say(config.CURSOR_MOVE_NOTE)
    server_runs: dict[str, dict] = {}
    if cfg.get("server") and config.read_token(str(cfg["server"])):
        api = api_from_config(cfg)
        try:
            runs_list = api.my_runs()
            server_runs = {r["run_id"]: r for r in runs_list}
            project_ids = {int(r.get("project_id") or 0) for r in runs_list if int(r.get("project_id") or 0) > 0}
            for pid in sorted(project_ids):
                budget = api.budget(pid)
                if budget:
                    say(("Token budget reached: " if budget.get("exceeded") else "Token budget: ")
                        + budget_summary(budget) + f" (project {pid})")
        except UpdateRequired as e:
            say(selfupdate.deferred_message(selfupdate.open_jobs(), e.version))
        except ApiError as e:
            say(f"(could not read the server's view: {e.message})")
    last = selfupdate.last_update_line()
    if last:
        say("Last update: " + last)
    if not runs and not server_runs:
        say("No open runs.")
        return
    for run_id, entry in runs.items():
        if entry.get("mode") == "interactive":
            try:
                _keep_lease(api_for_run(entry), run_id, entry)
            except (typer.Exit, UpdateRequired):
                pass
        entry = config.runs().get(run_id, entry)
        lease = (server_runs.get(run_id) or {}).get("lease_expires_at") or entry.get("lease_expires_at") or "?"
        say(f"{entry.get('key')}  {entry.get('kind')}  ({entry.get('mode')})  lease until {lease}")
        if entry.get("workspace"):
            say(f"  workspace: {entry['workspace']}")
            last = jobrun.tail(Path(str(entry["workspace"])) / "agent.log", 3)
            if last:
                say("  " + last.replace("\n", "\n  ")[:600])
    for run_id, r in server_runs.items():
        if run_id not in runs:
            say(f"{r.get('ticket_key') or 'draft'}  {r.get('kind')}  on {r.get('machine')}  lease until {r.get('lease_expires_at')}")


# --- proposals ---------------------------------------------------------------------------------------------------

def _context(project: Optional[int]) -> tuple[Any, int, str]:
    """(api, project id, from_ticket): the current job's when inside one, else the config's server."""
    entry: dict = {}
    run_id = ""
    if os.environ.get("TRUN_RUN_ID") or Workspace.containing(Path.cwd()) is not None:
        try:
            run_id, entry = find_run("")
        except typer.Exit:
            entry = {}
    api = api_for_run(entry) if entry else api_from_config()
    if entry and run_id:
        _keep_lease(api, run_id, entry)
    pid = project or int(entry.get("project_id") or 0)
    if not pid:
        try:
            mine = [p for p in api.projects() if p.get("github_repo") and p.get("role") in ("owner", "member", "admin")]
        except ApiError as e:
            _api_error(e)
        if len(mine) != 1:
            fail("Pass --project ID." + (" Your projects: " + ", ".join(f"{p['id']} {p['name']}" for p in mine) if mine else ""))
        pid = int(mine[0]["id"])
    from_ticket = str(entry.get("key") or "") if entry.get("kind") in ("implement", "review") else ""
    return api, pid, from_ticket


def _say_proposal(result: dict, applied: str) -> None:
    if isinstance(result, dict) and result.get("proposal"):
        p = result["proposal"]
        say(f"Sent to the project owners as proposal #{p.get('id')}: {result.get('notice') or ''}".rstrip())
    else:
        say(applied + " " + str((result or {}).get("notice") or "") + " (you are an owner, so it applied directly)")


@propose_app.command("ticket")
def propose_ticket(title: str = typer.Option(..., "--title"),
                   body_file: Optional[Path] = typer.Option(None, "--body-file", help="The description (markdown)."),
                   bug_of: str = typer.Option("", "--bug-of", help="The ticket this is a bug in."),
                   reason: str = typer.Option("", "--reason", help="Why (the owners read it)."),
                   project: Optional[int] = typer.Option(None, "--project")) -> None:
    """A new ticket (follow-up work or a bug). In a shared project this is a proposal until an owner approves it."""
    api, pid, from_ticket = _context(project)
    body = ""
    if body_file is not None:
        try:
            body = body_file.read_text(encoding="utf-8")
        except OSError as e:
            fail(f"Could not read {body_file}: {e}")
    try:
        form = api.ticket_form(pid, bug_of)
        ticket_input = dict(form.get("input") or {})
        ticket_input.update({"summary": title, "description": body})
        if bug_of:
            ticket_input["bug_of"] = bug_of
        result = api.create_ticket(pid, ticket_input, reason, from_ticket)
    except ApiError as e:
        _api_error(e)
    _say_proposal(result, "Created " + str(result.get("key") or "") + ".")


@propose_app.command("edit", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def propose_edit(ctx: typer.Context, key: str = typer.Argument(..., help="The ticket to change."),
                 reason: str = typer.Option("", "--reason"),
                 project: Optional[int] = typer.Option(None, "--project")) -> None:
    """Change fields of a ticket: `trun propose edit KEY --summary "…" --description-file notes.md --priority must`.
    The change is merged over the ticket's current form, then sent."""
    changes = _field_args(list(ctx.args))
    if not changes:
        fail("Name at least one field to change, e.g. --summary \"…\" or --description-file F.")
    api, _, from_ticket = _context(project)
    try:
        current = api.ticket(key)
    except ApiError as e:
        _api_error(e)
    ticket_input = current.get("input")
    if not isinstance(ticket_input, dict):
        fail(f"{key} is in progress, so it cannot be changed now.")
    unknown = [k for k in changes if k not in ticket_input]
    if unknown:
        fail("Unknown field(s): " + ", ".join(unknown) + ". Fields: " + ", ".join(sorted(ticket_input)))
    for name, value in changes.items():
        if name in ("criteria", "metrics"):
            try:
                value = json.loads(value)
            except ValueError:
                fail(f"--{name} must be JSON (a list of objects).")
        elif name == "depends_on":
            value = [s.strip() for s in value.split(",") if s.strip()]
        ticket_input[name] = value
    try:
        result = api.edit_ticket(key, ticket_input, reason, from_ticket if from_ticket != key else "")
    except ApiError as e:
        _api_error(e)
    _say_proposal(result, "Saved " + key + ".")


def _field_args(args: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    while i < len(args):
        arg = args[i]
        if not arg.startswith("--"):
            fail(f"Unexpected argument {arg!r}: use --field value.")
        name, eq, value = arg[2:].partition("=")
        if not eq:
            if i + 1 >= len(args):
                fail(f"--{name} needs a value.")
            value = args[i + 1]
            i += 1
        i += 1
        name = name.replace("-", "_")
        if name.endswith("_file"):
            try:
                value = Path(value).read_text(encoding="utf-8")
            except OSError as e:
                fail(f"Could not read {value}: {e}")
            name = name[: -len("_file")]
        out[name] = value
    return out


@propose_app.command("requirement")
def propose_requirement(text: str = typer.Option(..., "--text", help="The requirement."),
                        kind: str = typer.Option("functional", "--kind"),
                        priority: str = typer.Option("", "--priority"),
                        area: str = typer.Option("", "--area"),
                        rid: str = typer.Option("", "--id", help="The id (default: the next free one)."),
                        source: str = typer.Option("", "--source"),
                        edit: str = typer.Option("", "--edit", help="Change this existing requirement instead."),
                        reason: str = typer.Option("", "--reason"),
                        project: Optional[int] = typer.Option(None, "--project")) -> None:
    """A new requirement (or --edit ID a change to one)."""
    api, pid, from_ticket = _context(project)
    fields = {"id": rid, "area": area, "kind": kind, "priority": priority, "text": text, "source": source}
    try:
        if edit:
            result = api.edit_requirement(pid, edit, fields, reason, from_ticket)
        else:
            result = api.add_requirement(pid, fields, reason, from_ticket)
    except ApiError as e:
        _api_error(e)
    _say_proposal(result, ("Saved " + edit) if edit else ("Added " + str(result.get("id") or "") + "."))


# --- requirements and backlog files ------------------------------------------------------------------------------

@app.command("export-requirements")
def export_requirements(project: int = typer.Option(..., "--project", help="The project to export."),
                        backlog: bool = typer.Option(False, "--backlog", help="The whole backlog: epics, requirements and work items."),
                        output: Optional[Path] = typer.Option(None, "--output", "-o", help="Write here (default: stdout).")) -> None:
    """Download the project's requirements (or with --backlog its whole backlog) as a work items JSON file that
    another ticket-runner imports. Ticket statuses are not included."""
    api = api_from_config()
    try:
        data = api.export_document(project, backlog)
    except ApiError as e:
        _api_error(e)
    if output is None:
        typer.echo(data.decode("utf-8"), nl=False)
        return
    try:
        output.write_bytes(data)
    except OSError as e:
        fail(f"Could not write {output}: {e}")
    doc = json.loads(data)
    excluded = doc.get("excluded") or []
    say(f"Wrote {output}: {len(doc.get('requirements') or {})} requirements, {len(doc.get('work_items') or [])} work items.")
    if excluded:
        say("Left out (they cannot be imported as work items): "
            + ", ".join(f"{e.get('key')} ({e.get('reason')})" for e in excluded))


@app.command("import-requirements")
def import_requirements(file: Path = typer.Argument(..., help="A requirements or backlog JSON file."),
                        project: int = typer.Option(..., "--project", help="The project to import into."),
                        check: bool = typer.Option(False, "--check", help="Only show what would change."),
                        reason: str = typer.Option("", "--reason", help="Why (a member's import goes to the owners).")) -> None:
    """Import a requirements file (or a whole backlog) into a project. In a shared project this is a proposal
    until an owner approves it in the browser."""
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as e:
        fail(f"Could not read {file}: {e}")
    api = api_from_config()
    try:
        result = api.import_document(project, file.name, text, check, reason)
    except ApiError as e:
        _api_error(e, "Import the requirements in the browser, on the project's Requirements page.")
    if check:
        say(str(result.get("notice") or ""))
        return
    _say_proposal(result, "Imported.")


# --- export ------------------------------------------------------------------------------------------------------

@app.command()
def export(project: int = typer.Option(..., "--project", help="The project to export."),
           branch: str = typer.Option("trun-export", "--branch")) -> None:
    """Owner: add the knowledge layout (and ticket-runner.yml only when settings differ) in a pull request. Never overwrites a file."""
    api = api_from_config()
    try:
        files = api.export_files(project)
        found = [p for p in api.projects() if int(p.get("id") or 0) == project]
    except ApiError as e:
        _api_error(e, "Export the project files in the browser, on the project's Settings page.")
    if not found or not found[0].get("github_repo"):
        fail("That project has no GitHub repository.")
    repo, base = str(found[0]["github_repo"]), str(found[0].get("base_branch") or "main")
    try:
        token = gh.token()
    except gh.GhError as e:
        fail(str(e))
    try:
        who = identity.find(repo=repo)
    except identity.IdentityError as e:
        fail(str(e))
    env = {**gh.job_env(gh_token=token), **who.env()}
    ws = Workspace.create("export-" + str(project))
    try:
        ws.clone(repo, env)
        git(["checkout", "--quiet", "-B", branch, "origin/" + base], cwd=ws.repo, env=env)
        for f in files:
            rel = Path(str(f.get("path") or ""))
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                fail(f"The server sent an unsafe path: {rel}")
            target = ws.repo / rel
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(f.get("content") or ""), encoding="utf-8")
        git(["add", "-A"], cwd=ws.repo, env=env)
        if git(["diff", "--cached", "--quiet"], cwd=ws.repo, env=env, check=False).returncode == 0:
            say("The repository already has these files. Nothing to export.")
            return
        git(["commit", "--quiet", "-m", "Add ticket-runner project files (trun export)"], cwd=ws.repo, env=env)
        git(["push", "--quiet", "-u", "origin", branch], cwd=ws.repo, env=env)
        body = ("The knowledge layout (`AGENTS.md`, `CLAUDE.md`, `docs/knowledge/`) and any saved documents that "
                "differ from the defaults, exported from ticket-runner by `trun export`. "
                "`ticket-runner.yml` is included only when a setting differs from the defaults. "
                "Existing files are left as they are.")
        done = gh.run(["pr", "create", "--base", base, "--head", branch, "--title", "Add project knowledge files",
                       "--body", body], env=env, cwd=str(ws.repo))
        if done.returncode != 0:
            fail("gh pr create failed: " + (done.stderr or done.stdout).strip())
        say("Opened " + done.stdout.strip())
    except GitError as e:
        fail(str(e))
    finally:
        ws.remove()


def _project_commands(project: dict) -> dict:
    """ticket-runner.yml of the project's base branch, as jobs will read it."""
    repo = str(project.get("github_repo") or "")
    if not repo:
        fail("That project has no GitHub repository.")
    try:
        token = gh.token()
    except gh.GhError as e:
        fail(str(e))
    env = gh.job_env(gh_token=token)
    env["TRUN_HOME"] = str(config.home())
    ws = Workspace.create("approve-" + str(project.get("id") or "project"))
    try:
        ws.clone(repo, env)
        base = str(project.get("base_branch") or "main")
        ws.checkout_base(base, env)
        cfg, note = projconf.read(ws.repo, None, base)
        if note:
            say(note)
        return cfg
    except (GitError, OSError) as e:
        fail(str(e))
        raise AssertionError
    finally:
        ws.remove()


@app.command("approve")
def approve_cmd(project: Optional[str] = typer.Argument(None, help="Project id, slug or name."),
                list_approved: bool = typer.Option(False, "--list", help="Show what is approved on this machine."),
                yes: bool = typer.Option(False, "--yes", "-y",
                                         help="Approve without asking (for a service setup).")) -> None:
    """Show a project's setup, services and cleanup commands (and the difference from the approved ones) and
    ask before they may run on this machine. trun work will not run them until they are approved."""
    if list_approved:
        rows = approve.listed()
        if not rows:
            say("Nothing is approved on this machine.")
            return
        for server, pid, item in rows:
            name = str(item.get("name") or "")
            say(f"{server}  project {pid}" + (f"  {name}" if name else "") + f"  {item.get('hash') or ''}")
        return
    if not project:
        fail("Pass a project (id, slug or name), or --list.")
    api = api_from_config()
    try:
        projects = api.projects()
    except ApiError as e:
        _api_error(e)
    picked = choose_work_project(projects, project)
    cfg = _project_commands(picked)
    pid = int(picked.get("id") or 0)
    if not approve.needs_approval(cfg):
        say("This project has no setup, services or cleanup commands; nothing to approve.")
        return
    previous = approve.entry(api.server, pid)
    say("This project's ticket-runner.yml runs these commands on this machine:")
    say(approve.format_commands(cfg))
    if previous and previous.get("commands") and previous.get("hash") != approve.digest(cfg):
        say("Changed since they were approved:")
        say(approve.format_diff(previous["commands"], cfg))
    elif approve.is_approved(api.server, pid, cfg):
        say("Already approved on this machine.")
        return
    if not yes:
        try:
            agreed = typer.confirm("Run these commands on this machine?", default=False)
        except click.exceptions.Abort:
            agreed = False
        if not agreed:
            fail("Not approved; the commands will not run. Run `trun approve` again and answer yes, or pass --yes.")
    approve.record(api.server, pid, cfg, str(picked.get("name") or ""))
    jobrun.unskip_project(pid)
    say("Approved. trun will ask again if these commands change.")


@app.command()
def trust(repository: str = typer.Argument(..., help="GitHub owner/repo whose signed CLI releases this machine installs.")) -> None:
    """Trust signed CLI releases from a GitHub repository. Releases built by that repository will be installed on
    this machine without asking. The server cannot set this; you type the command."""
    try:
        selfupdate.set_trusted_builds(repository, say)
    except selfupdate.UpdateFailed as e:
        fail(str(e))


@app.command()
def config_show() -> None:
    """Print config.toml (the token is not in it)."""
    say(str(config.config_path()))
    say(json.dumps(config.load(), indent=2))


def _cli_command() -> str:
    for arg in sys.argv[1:]:
        if arg.startswith("-"):
            continue
        return arg
    return ""


def main() -> None:
    try:
        app()
    except UpdateRequired as e:
        # The server needs a newer trun: install it from the server and run the same command again.
        # Never while a job is running, and never from a command the agent runs inside a job.
        jobs = selfupdate.open_jobs()
        work = _cli_command() == "work" and not selfupdate.inside_job()
        if work:
            if jobs:
                try:
                    selfupdate.wait_while_jobs_open(e.version, say, server=e.server)
                except KeyboardInterrupt:
                    raise SystemExit(130)
            try:
                selfupdate.install(Api(e.server), e.version, e.download, say)  # the download needs no token
            except selfupdate.UpdateFailed as failed:
                typer.echo(str(failed), err=True)
                raise SystemExit(1)
            return
        if jobs or selfupdate.job_is_open():
            selfupdate.log_update(server=e.server, to_version=e.version, result="deferred")
            typer.echo(selfupdate.deferred_message(jobs, e.version), err=True)
            raise SystemExit(1)
        try:
            selfupdate.install(Api(e.server), e.version, e.download, say)  # the download needs no token
        except selfupdate.UpdateFailed as failed:
            # fail() raises typer.Exit, which Typer only catches inside app(). This handler is outside it.
            typer.echo(str(failed), err=True)
            raise SystemExit(1)


if __name__ == "__main__":
    main()
