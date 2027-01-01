"""`trun agent add|list|remove|test`, and choosing a custom agent with `trun agent NAME`."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import typer
import typer.core

from . import adapters, config, custom, sandbox
from .workspace import temp_env


class AgentGroup(typer.core.TyperGroup):
    """`trun agent claude` still chooses an agent; `trun agent add` is a subcommand."""

    def resolve_command(self, ctx, args):  # type: ignore[no-untyped-def]
        if args and not str(args[0]).startswith("-") and args[0] not in self.commands:
            args = ["use", *args]
        return super().resolve_command(ctx, args)


agent_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    cls=AgentGroup,
    help="Choose a built-in agent, or add, list, remove and test a custom agent. "
         "`trun agent claude` (or grok, or codex) still chooses a built-in agent. "
         "`trun agent my-agent` chooses a custom agent already saved in config.toml.",
)


def _say(text: str) -> None:
    typer.echo(text)


def _fail(text: str, code: int = 1) -> None:
    typer.echo(text, err=True)
    raise typer.Exit(code)


def _ask(label: str, explain: str, default: str = "") -> str:
    _say(explain)
    return str(typer.prompt(label, default=default, show_default=bool(default))).strip()


def _split_list(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            value = json.loads(text)
        except ValueError:
            _fail("Could not read that list. Use a JSON list of strings, or words separated by spaces.")
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            _fail("That value must be a list of strings.")
        return [str(x) for x in value]
    return text.split()


@agent_app.command("add")
def add_agent(
    name: str = typer.Argument(..., help="Custom agent name: lowercase letters, digits and dashes."),
    preset: str = typer.Option("", "--preset", help="Start from a preset shipped in this CLI, e.g. gemini."),
    command: Optional[list[str]] = typer.Option(None, "--command", help="One argument of the command. Repeat for each argument. Must include {prompt}."),
    model: Optional[str] = typer.Option(None, "--model", help="Model passed as {model}. Empty drops --model {model}."),
    review_model: Optional[str] = typer.Option(None, "--review-model", help="Model for review jobs. Falls back to --model."),
    check: Optional[list[str]] = typer.Option(None, "--check", help="One argument of the sign-in check. Repeat. Exit 0 means signed in."),
    state: Optional[list[str]] = typer.Option(None, "--state", help="A folder the sandbox lets the agent write. Repeat."),
    pass_env: Optional[list[str]] = typer.Option(None, "--pass-env", help="An environment variable NAME to pass. Never a value."),
    output: Optional[str] = typer.Option(None, "--output", help='Output format: text, or claude, grok, cursor, codex.'),
    yes: bool = typer.Option(False, "--yes", "-y", help="Save without asking the remaining questions."),
) -> None:
    """Add a custom coding agent from this machine's config.toml.

    Asks for the command, model, sign-in check, state folders and API key variable name,
    explains each in one line, shows the result and saves it. Pass options to skip the questions.

    Example:

      trun agent add my-agent --command my-agent --command run --command --auto-approve --command --model --command '{model}' --command '{prompt}' --state ~/.my-agent --pass-env MY_AGENT_API_KEY --yes
    """
    problem = custom.name_problem(name)
    if problem:
        _fail(problem)
    settings: dict[str, Any] = {}
    presets = custom.presets()
    interactive = not yes and sys.stdin.isatty()
    if not preset and interactive and presets and command is None:
        _say("Presets in this trun (checked against the program or its official documentation):")
        for key, item in presets.items():
            _say(f"  {key}: {item.get('title') or key}")
        chosen = _ask("Preset", "Type a preset name, or leave empty to enter the command yourself.", "")
        preset = chosen
    if preset:
        if preset not in presets:
            _fail("Unknown preset. Presets in this trun: " + (", ".join(presets) or "none") + ".")
        item = presets[preset]
        settings = {k: item[k] for k in custom.CUSTOM_FIELDS if k in item}
        _say("Using preset " + preset + ". " + str(item.get("verified") or ""))
    if command:
        settings["command"] = list(command)
    elif "command" not in settings:
        if not interactive:
            _fail("command is required. Pass --command once per argument, including {prompt}.")
        raw = _ask("Command",
                   "Command: the program and its arguments, as a JSON list. Include {prompt}. "
                   "trun runs it without a shell. Example: [\"my-agent\", \"run\", \"{prompt}\"]")
        settings["command"] = _split_list(raw)
    if model is not None:
        settings["model"] = model
    elif "model" not in settings and interactive:
        settings["model"] = _ask("Model", "Model: optional. Replaces {model} in the command. Leave empty to drop --model {model}.", "")
    if review_model is not None:
        settings["review_model"] = review_model
    elif "review_model" not in settings and interactive:
        value = _ask("Review model", "Review model: optional. Used on review jobs; falls back to Model.", "")
        if value:
            settings["review_model"] = value
    if check:
        settings["check"] = list(check)
    elif "check" not in settings and interactive:
        raw = _ask("Sign-in check",
                   "Sign-in check: optional command as a JSON list. Exit 0 means signed in. Example: [\"my-agent\", \"status\"]",
                   "")
        if raw:
            settings["check"] = _split_list(raw)
    if state:
        settings["state"] = list(state)
    elif "state" not in settings and interactive:
        raw = _ask("State folders",
                   "State folders: folders the sandbox lets this agent write, as a JSON list. Example: [\"~/.my-agent\"]",
                   "")
        if raw:
            settings["state"] = _split_list(raw)
    if pass_env:
        settings["pass_env"] = list(pass_env)
    elif "pass_env" not in settings and interactive:
        raw = _ask("API key variable",
                   "API key variable name: optional. Names only, never values. Example: MY_AGENT_API_KEY",
                   "")
        if raw:
            settings["pass_env"] = _split_list(raw.replace(",", " "))
    if output is not None:
        settings["output"] = output
    elif "output" not in settings and interactive:
        settings["output"] = _ask("Output",
                                  "Output: text (plain live log, usage unavailable) or a JSON format trun already reads: claude, grok, cursor, codex.",
                                  "text") or "text"
    settings.setdefault("output", "text")
    try:
        clean = custom.validate(name, {k: v for k, v in settings.items() if v not in ("", None, []) or k == "command"})
    except custom.CustomError as e:
        _fail(str(e))
    _say("This will be saved in " + str(config.config_path()) + ":")
    _say("")
    _say(f'agent = "{name}"')
    _say(custom.format_toml(name, clean).rstrip())
    if interactive:
        if not typer.confirm("Save this agent?", default=True):
            _fail("Not saved.")
    cfg = config.load()
    agents = dict(cfg.get("agents") or {})
    agents[name] = {k: clean[k] for k in custom.CUSTOM_FIELDS if clean.get(k) not in ("", None, []) or k in ("command", "output")}
    if not agents[name].get("output"):
        agents[name]["output"] = "text"
    cfg["agents"] = agents
    cfg["agent"] = name
    config.save(cfg)
    _say(f"Saved custom agent {name}. Run `trun agent test {name}` before `trun work`.")


@agent_app.command("list")
def list_agents() -> None:
    """List built-in agents and custom agents saved in config.toml."""
    cfg = config.load()
    current = str(cfg.get("agent") or "")
    _say("Built-in: " + ", ".join(config.OFFERED_AGENTS) + " (cursor still accepted).")
    names = custom.custom_names(cfg)
    if not names:
        _say("Custom: none. Add one with `trun agent add NAME`.")
    else:
        _say("Custom:")
        for name in names:
            mark = " (chosen)" if name == current else ""
            _say(f"  {name}{mark}")
    if current:
        _say("Chosen: " + current)


@agent_app.command("remove")
def remove_agent(name: str = typer.Argument(..., help="Custom agent name to remove.")) -> None:
    """Remove a custom agent from config.toml. Built-in agents cannot be removed."""
    if custom.is_builtin(name):
        _fail(f"{name} is built in and cannot be removed.")
    cfg = config.load()
    agents = dict(cfg.get("agents") or {})
    if name not in agents or not custom.is_custom_name(name):
        _fail(f"No custom agent named {name}.")
    agents.pop(name, None)
    cfg["agents"] = agents
    if str(cfg.get("agent") or "") == name:
        cfg["agent"] = "claude"
        _say("Chosen agent was " + name + "; now claude. Run `trun agent …` to choose another.")
    config.save(cfg)
    _say("Removed custom agent " + name + ".")


def _practice_trun(bin_dir: Path, report_path: Path) -> None:
    script = bin_dir / "trun"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"path = {str(report_path)!r}\n"
        "open(path, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n"
        "print('practice report recorded')\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _line(ok: bool, text: str, hint: str = "") -> bool:
    _say(("ok" if ok else "FAIL") + "  " + text + ((" — " + hint) if (not ok and hint) else ""))
    return ok


@agent_app.command("test")
def test_agent(
    name: Optional[str] = typer.Argument(None, help="Agent to test. Default: the agent chosen in config.toml."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the token warning (for a script)."),
) -> None:
    """Run a small practice job with the real sandbox. Does not take a ticket or contact GitHub.

    Says beforehand that it uses a few tokens. Checks, one line each, that the agent starts,
    is signed in, can edit a file, can run a command, can report back through a practice
    `trun` report, and ends by itself.

    Example:

      trun agent test my-agent
    """
    cfg = config.load()
    agent = str(name or cfg.get("agent") or "")
    if not agent:
        _fail("No agent chosen. Run `trun agent claude` or `trun agent add NAME`.")
    if not custom.known_agent(agent, cfg):
        _fail("Unknown agent. Use a built-in name, or add a custom agent with `trun agent add`.")
    _say("This practice job uses a few tokens. It does not take a ticket or contact GitHub.")
    if not yes:
        try:
            if not typer.confirm("Run the practice job?", default=True):
                _fail("Not run.")
        except Exception:  # noqa: BLE001 - no terminal
            pass
    try:
        ad = adapters.adapter(agent)
    except (ValueError, custom.CustomError) as e:
        _fail(str(e))
    settings = config.agent_settings(cfg, agent)
    binary = ad.find_bin(str(settings.get("bin") or settings.get("command", [""])[0] if isinstance(settings.get("command"), list) else settings.get("bin") or ""))
    if custom.is_custom(agent, cfg):
        try:
            custom.settings_of(agent, cfg)
        except custom.CustomError as e:
            _fail(str(e))
        command = custom.settings_of(agent, cfg)["command"]
        binary = ad.find_bin(command[0])
    if binary is None:
        _fail(f"The agent `{agent}` is not installed here.")
    signed, message = adapters.check_signed_in(agent, binary)
    root = Path(tempfile.mkdtemp(prefix="trun-agent-test-"))
    work = root / "work"
    work.mkdir()
    marker = work / "edited.txt"
    command_out = work / "command.txt"
    report_path = root / "report.json"
    bin_dir = root / "bin"
    bin_dir.mkdir()
    _practice_trun(bin_dir, report_path)
    prompt = (
        "This is a practice job for trun. Do not contact GitHub and do not take a ticket.\n"
        f"1. Write the word ok into the file {marker}.\n"
        f"2. Run a command that writes ok into the file {command_out}.\n"
        "3. Run: trun report done --pr https://example.invalid/practice --test-cmd true\n"
        "4. Then exit. Do not wait for more input.\n"
    )
    extra = config.agent_extra_args(settings, "implement") if not custom.is_custom(agent, cfg) else (
        ["--model", config.model_for_job(settings, "implement")] if config.model_for_job(settings, "implement") else []
    )
    flags = settings.get("flags") if isinstance(settings.get("flags"), list) else None
    argv = ad.argv(binary, prompt, flags, extra)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "TMPDIR") if k in os.environ}
    env.update(ad.env())
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    tmp = root / "tmp"
    tmp.mkdir()
    env.update({**temp_env(tmp), **ad.temp_env(tmp)})
    box = None
    try:
        box = sandbox.Session.for_job({**cfg, "sandbox": cfg.get("sandbox") or "auto"}, root, agent=agent)
    except sandbox.SandboxError as e:
        _fail(str(e))
    if box is not None and not box.active:
        _say("Sandbox: off for this practice job (" + (box.why_off or "unavailable") + ").")
    elif box is not None:
        _say(sandbox.start_line(cfg))
    wrapped = box.wrap(argv, cwd=work) if box is not None else argv
    started_ok = False
    ended_ok = False
    output = ""
    quiet = float(cfg.get("quiet_seconds") or 300)
    limit = min(float(cfg.get("max_minutes") or 60) * 60, 10 * 60)
    try:
        proc = subprocess.Popen(
            wrapped, cwd=str(work), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, text=True,
        )
        started_ok = True
    except OSError as e:
        _line(False, "starts", f"the agent did not start: {e}")
        raise typer.Exit(1)
    deadline = time.time() + limit
    last = time.time()
    chunks: list[str] = []
    assert proc.stdout is not None
    why = ""
    while True:
        if proc.poll() is not None:
            rest = proc.stdout.read() or ""
            if rest:
                chunks.append(rest)
            ended_ok = True
            break
        ready = False
        try:
            import select
            readable, _, _ = select.select([proc.stdout], [], [], 0.2)
            ready = bool(readable)
        except (OSError, ValueError):
            time.sleep(0.2)
        if ready:
            line = proc.stdout.readline()
            if line:
                chunks.append(line)
                last = time.time()
        now = time.time()
        if now - last > min(quiet, 30):
            why = "quiet"
            proc.kill()
            break
        if now > deadline:
            why = "time"
            proc.kill()
            break
    output = "".join(chunks)
    failed = False
    failed |= not _line(started_ok, "starts")
    if signed is True:
        _line(True, "signed in")
    elif signed is False:
        failed = True
        _line(False, "signed in", message or "sign in to the agent, then run this test again")
    else:
        if adapters.looks_not_signed_in(output):
            failed = True
            _line(False, "signed in", "the agent said it is not signed in")
        else:
            _line(True, "signed in (no check command; the run did not say it was signed out)")
    edited = marker.is_file() and "ok" in marker.read_text(encoding="utf-8", errors="replace")
    if not edited:
        hint = "the agent could not edit a file"
        if custom.is_custom(agent, cfg):
            hint += ". If the sandbox blocked a folder, add it to state in config.toml"
        else:
            hint += ". If the sandbox blocked a folder, add it to sandbox_write"
        blocked = sandbox.explain_failure(box, output) if box is not None else ""
        failed = True
        _line(False, "edits a file", blocked or hint)
    else:
        _line(True, "edits a file")
    ran = command_out.is_file() and "ok" in command_out.read_text(encoding="utf-8", errors="replace")
    if not ran:
        failed = True
        _line(False, "runs a command", "the agent did not run a command that writes " + str(command_out))
    else:
        _line(True, "runs a command")
    reported = report_path.is_file()
    if not reported:
        failed = True
        hint = "the agent ended without a practice `trun report`"
        if why == "quiet":
            hint = "the agent waited for an answer or went quiet. Use its run-without-asking option"
        _line(False, "reports back", hint)
    else:
        _line(True, "reports back")
    if why == "quiet":
        failed = True
        _line(False, "ends by itself", "the agent waited for an answer. Pass its unattended / auto-approve option in command")
    elif why == "time":
        failed = True
        _line(False, "ends by itself", "the agent ran past the time limit")
    elif not ended_ok:
        failed = True
        _line(False, "ends by itself", "the agent was still running")
    else:
        _line(True, "ends by itself")
    shutil.rmtree(root, ignore_errors=True)
    if failed:
        raise typer.Exit(1)
    _say("All checks passed.")


def choose_custom(name: str, yes: bool) -> None:
    """`trun agent NAME` for a custom agent already saved in config.toml."""
    from .main import confirm_unattended

    cfg = config.load()
    try:
        settings = custom.settings_of(name, cfg)
    except custom.CustomError as e:
        _fail(str(e))
    binary = adapters.CustomAdapter(name, settings).find_bin(settings["command"][0])
    if binary is None:
        _fail(f"`{settings['command'][0]}` was not found on PATH. Install it, then run `trun agent {name}` again.")
    confirm_unattended(cfg, name, yes)
    cfg = config.load()
    cfg["agent"] = name
    config.save(cfg)
    _remember_command(cfg, name, settings)
    _say(f"Agent: {name} ({binary}).")
    if custom.usage_unavailable(name, cfg):
        _say(custom.WEEKLY_LIMIT_NOTE)


def _remember_command(cfg: dict, name: str, settings: dict) -> None:
    cfg["accepted_agent_command"] = custom.command_fingerprint(settings)
    cfg["accepted_agent_name"] = name
    config.save(cfg)


def command_changed(cfg: dict, name: str) -> bool:
    if not custom.is_custom(name, cfg):
        return False
    try:
        settings = custom.settings_of(name, cfg)
    except custom.CustomError:
        return True
    return str(cfg.get("accepted_agent_command") or "") != custom.command_fingerprint(settings)
