"""Starting the coding agent, its prompt, and the ticket's git worktree. Port of src/agent.php.

Also holds agent_config() from src/bootstrap.php: it needs project_skill_path() from workitems, and
config.py is imported by every service, so it lives here to avoid a cycle.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shlex
import subprocess
from typing import Any

from ..db import Connection
from ..config import app_root, data_dir, cli_command, env_value, now_iso
from ..coerce import lower, rtrim, to_int, to_str, trim
from .evidence import capture_command
from .projects import list_project_documents, project_by_id
from .prverify import (
    declared_after_merge_commands,
    declared_app_start_command,
    declared_browser_check_paths,
    declared_build_commands,
    declared_pr_sections,
)
from .cypress import cypress_prompt_block
from .review import review_comments_prompt
from .tickets import load_ticket
from .untrusted import wrap_untrusted
from .workitems import project_skill_path, ticket_dependencies, work_item_prompt_block


def agent_config() -> dict:
    """Agent settings from the environment (bootstrap.php agent_config). REPO_PATH is required."""
    root = app_root()
    return {
        "agent_bin": env_value("AGENT_BIN", "agent"),
        "cli_command": cli_command(),
        "app_root": root,
        "repo_path": env_value("REPO_PATH"),
        "base_branch": env_value("BASE_BRANCH", "main"),
        "skill_path": root + "/docs/skill.md",
        "project_skill": project_skill_path(),
        "skill_template": root + "/templates/project-skill/SKILL.md",
        "plan_path": root + "/docs/project-plan.md",
        "big_picture_path": root + "/docs/big-picture.md",
        "log_path": root + "/data/agent.log",
        "pid_path": root + "/data/agent.pid",
    }


def _get(arr: dict, key: str, default: Any = "") -> Any:
    """`$arr[$key] ?? $default`."""
    value = arr.get(key) if isinstance(arr, dict) else None
    return default if value is None else value


def _cut_bytes(text: str, length: int) -> str:
    """substr($text, 0, $length): bytes, not characters."""
    return text.encode()[:length].decode("utf-8", errors="ignore")


def _tail_bytes(text: str, length: int) -> str:
    """substr($text, -$length)."""
    return text.encode()[-length:].decode("utf-8", errors="ignore")


def _safe_key(key: str) -> str:
    """preg_replace('/[^A-Za-z0-9._-]/', '_', $key): byte by byte, as PHP does without the u flag."""
    safe = re.sub(rb"[^A-Za-z0-9._-]", b"_", key.encode()).decode()
    return safe if safe != "" else "ticket"


def skill_rule_markdown(config: dict) -> str:
    """Always-on rule for the checkout. Paths in here are portable: Cursor loads this file when the
    workspace opens, and the agent may commit it."""
    project = to_str(_get(config, "project_skill"))
    project_bullet = (
        "- Project skill: none for this checkout.\n"
        if project == ""
        else f"- Project skill: `{project}` in this checkout. What this repo is, how it is built, and the rules that must not be broken. If it is missing, create it from the template path in the task prompt, on the ticket branch. Update it before you report and commit it.\n"
    )
    return (
        "---\n"
        "description: Where to find skills when this workspace opens\n"
        "alwaysApply: true\n"
        "---\n\n"
        "# Skills\n\n"
        "Before changing code, read the skills below. Cursor loads them from these folders when the workspace opens.\n\n"
        + project_bullet
        + "- Ticket skill: `docs/skill.md` in the ticket-runner root (the other workspace; the task prompt has its path). Branch, pull request, tests, and how to report.\n"
        "- This project's skills and knowledge hub are listed in the task prompt. Read them before you change code.\n"
        "- Workflow skills on this machine: `~/.cursor/skills/` and `~/.agents/skills/`. Read `using-agent-skills` first, then the skill that matches the work.\n\n"
        "This checkout's skill folders are `.cursor/skills/` and `.agents/skills/`.\n\n"
        "This file is `.cursor/rules/skills.mdc`. Commit it on the ticket branch when it is new.\n"
    )


def skill_rule_path(config: dict) -> str:
    return rtrim(to_str(config["repo_path"]), "/") + "/.cursor/rules/skills.mdc"


def install_skill_rule(config: dict) -> None:
    """Write the skills rule into the checkout so it is there when the agent opens the workspace."""
    repo = to_str(_get(config, "repo_path"))
    if repo == "" or not os.path.isdir(repo):
        raise RuntimeError("REPO_PATH is not a directory.")
    path = skill_rule_path(config)
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        try:
            os.makedirs(directory, mode=0o755, exist_ok=True)
        except OSError:
            raise RuntimeError("Could not create .cursor/rules in the checkout.") from None
    body = skill_rule_markdown(config)
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8", newline="") as fh:
                if fh.read() == body:
                    return
        except OSError:
            pass
    try:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(body)
    except OSError:
        raise RuntimeError("Could not write the skills rule.") from None


def ticket_prompt_blocks(ticket: dict, remote: bool = False, members: set[str] | None = None) -> dict[str, str]:
    """The ticket's parts of the agent prompt, shared by the server-run agent (agent_command) and the jobs
    API briefs. remote=True leaves out server paths: the chat block names no log file and attachments are
    listed with their API URL (ticket["attachments"] items carry "url" instead of "path")."""
    key = to_str(ticket["ticket_key"])
    author = trim(to_str(_get(ticket, "author_login")))
    previous = trim(to_str(_get(ticket, "help_note")))
    previous_block = (
        ""
        if previous == ""
        else (
            "\nThis ticket was run before and stopped. Why it stopped, and the details people added since (follow them):\n"
            + wrap_untrusted("earlier-agent-notes", previous, author="earlier agents and people")
            + "\n\nThe branch or a pull request may already exist. Follow the skill's re-run rules.\n"
        )
    )
    chat_block = ticket_chat_prompt(key, with_path=not remote)
    review_block = ""
    existing_prs = trim(to_str(_get(ticket, "pr_urls")))
    comment_block = review_comments_prompt(to_str(_get(ticket, "pr_comments")), members)
    if existing_prs != "" or comment_block != "":
        review_block = "\n"
        if existing_prs != "":
            review_block += f"This ticket already has a pull request. Update it. Do not open another.\n{existing_prs}\n"
        if comment_block != "":
            review_block += "\n" + comment_block
    summary = to_str(ticket["summary"])
    description = to_str(ticket["description"])
    if description != "":
        description = wrap_untrusted("ticket-text", description, author=author)
    attachment_block = ""
    files = _get(ticket, "attachments", [])
    if isinstance(files, dict):
        files = list(files.values())
    if isinstance(files, list) and files:
        lines = []
        for file in files:
            if not isinstance(file, dict):
                continue
            where = to_str(_get(file, "url")) if remote else to_str(_get(file, "path"))
            lines.append("- " + to_str(_get(file, "filename")) + " (" + where + ")")
        if lines:
            attachment_block = (
                "\nAttachments, read these files, they are part of the ticket:\n"
                + wrap_untrusted("attachments", "\n".join(lines), author="ticket attachments")
                + "\n"
            )
    work_item_block = ""
    work_item = ticket.get("work_item")
    if isinstance(work_item, dict) and isinstance(work_item.get("spec"), dict):
        spec_text = work_item_prompt_block(
            work_item["spec"],
            work_item["epic"] if isinstance(work_item.get("epic"), dict) else None,
            work_item["meta"] if isinstance(work_item.get("meta"), dict) else {},
        )
        ac_ids = []
        criteria = _get(work_item["spec"], "acceptance_criteria", [])
        if isinstance(criteria, dict):
            criteria = list(criteria.values())
        for ac in criteria if isinstance(criteria, list) else []:
            if isinstance(ac, dict) and ac.get("id") is not None:
                ac_ids.append(to_str(ac["id"]))
        work_item_block = "\n" + wrap_untrusted("work-item", spec_text, author=author or "the backlog") + "\n"
        if ac_ids:
            work_item_block += (
                "\nThe pull request body must have a `## Acceptance criteria` section that names every criterion ("
                + ", ".join(ac_ids)
                + ") and says which test, eval, benchmark or checklist verifies it and the measured result. The report command refuses done without it.\n"
            )
    dependency_line = ""
    if work_item_block == "":
        deps = ticket_dependencies(ticket)
        if deps:
            dependency_line = "\nDepends on (done before this ticket starts): " + ", ".join(deps) + ".\n"
    bug = bug_prompt_block(ticket)
    return {
        "summary": summary,
        "description": description,
        "previous": previous_block,
        "chat": chat_block,
        "review": review_block,
        "attachments": attachment_block,
        "work_item": work_item_block,
        "dependencies": dependency_line,
        "bug": bug,
    }


def agent_command(config: dict, ticket: dict) -> list[str]:
    cli = to_str(config.get("cli_command") or "") or cli_command()
    app = to_str(config.get("app_root"))
    key = to_str(ticket["ticket_key"])
    report = cli + " report --key " + key
    ghpr = cli + " pr"
    resource = cli + " resource --key " + key
    base = to_str(config.get("base_branch"))
    skill = to_str(config.get("skill_path"))
    blocks = ticket_prompt_blocks(ticket)
    summary = blocks["summary"]
    description = blocks["description"]
    previous_block = blocks["previous"]
    chat_block = blocks["chat"]
    review_block = blocks["review"]
    attachment_block = blocks["attachments"]
    work_item_block = blocks["work_item"]
    dependency_line = blocks["dependencies"]
    document_block = ""
    skill_docs: list[str] = []
    knowledge_docs: list[str] = []
    documents = config.get("documents") if isinstance(config.get("documents"), list) else []
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        line = "- " + to_str(_get(doc, "title")) + " (" + to_str(_get(doc, "path")) + ")"
        if _get(doc, "role") == "knowledge":
            knowledge_docs.append(line)
        else:
            skill_docs.append(line)
    if skill_docs:
        document_block += "\nProject skills. Read each file before you change code:\n" + "\n".join(skill_docs) + "\n"
    skill_bodies: list[str] = []
    for doc in documents:
        if isinstance(doc, dict) and _get(doc, "role") != "knowledge" and os.path.isfile(to_str(_get(doc, "path"))):
            with open(to_str(doc["path"]), encoding="utf-8", errors="replace", newline="") as fh:
                skill_bodies.append(fh.read())
    declared_sections = declared_pr_sections(skill_bodies)
    if declared_sections:
        document_block += (
            "\nThe project skills require these pull request sections, each with content: "
            + ", ".join("`## " + h + "`" for h in declared_sections)
            + ". The report command refuses done without them. Follow the skill that asks for each one.\n"
        )
    build_commands = declared_build_commands(skill_bodies)
    if build_commands:
        document_block += (
            "\nThe project must build. Run each of these in your checkout and fix every error before you push: "
            + "; ".join("`" + c + "`" for c in build_commands)
            + ". The report command runs them again after your tests and refuses done if any fails. Do not push a pull request whose build you have not seen pass.\n"
        )
    browser_paths = declared_browser_check_paths(skill_bodies)
    if browser_paths:
        app_command = declared_app_start_command(skill_bodies)
        document_block += (
            "\nTest your change in the running app. When this ticket changes "
            + ", ".join("`" + p + "`" for p in browser_paths)
            + ", start the app"
            + (
                " with `" + app_command + "` from the root of your checkout. It gives you your own copy of the database, starts the API and the dashboard, and prints their URLs and where the login is; read the login from that file and never print it"
                if app_command != ""
                else ""
            )
            + ". Sign in in Chrome with the chrome-devtools tools and create the data you need through the app, the way a user would, then use every screen and flow this ticket touches."
            + " Read the console and the network requests while you do, and fix every error and failed request."
            + " The report command reads your log and refuses done unless it shows you opened app pages past the sign-in screen, created or changed something through a page, and read the console and the network requests."
            + " If the app will not start or you cannot sign in, fix that or report need_help; a note in the pull request does not replace the check.\n"
        )
    if knowledge_docs:
        document_block += "\nKnowledge hub. Read these so you understand the project before you change code:\n" + "\n".join(knowledge_docs) + "\n"
    style_path = to_str(_get(config, "style_path"))
    if style_path != "":
        document_block += (
            f"\nStyle page: {style_path}. It is this project's look: colours, type, spacing, components and screen layouts. Read it before you build or change any UI, and make the UI match it."
            " The components it shows (buttons, selects, inputs, tables, dialogs and the rest) are shared: every screen uses the same ones from the project's shared component folder, so find and reuse them instead of building or copying a control in a feature."
            " If a shared component is missing or needs a new option, add it to the shared folder in this pull request so other screens can use it. Take colours, type and spacing from the project's theme tokens, never hard-coded values."
            " Do not invent a look the page does not show. If the ticket needs UI it does not cover, report need_help and say what is missing.\n"
        )
    project_skill = to_str(_get(config, "project_skill"))
    skill_block = (
        "\n`.cursor/rules/skills.mdc` is already in this checkout and applies as soon as the workspace opens. It lists where skills are. Follow it.\n"
        "Workflow skills on this machine live in `~/.cursor/skills/` and `~/.agents/skills/`. Read `using-agent-skills` before you start.\n"
    )
    if project_skill != "":
        template = to_str(_get(config, "skill_template"))
        plan = to_str(_get(config, "plan_path"))
        big_picture = to_str(_get(config, "big_picture_path"))
        skill_block += (
            f"\nProject skill: `{project_skill}` in this checkout describes what the project is and how it is built. Read it before you start."
            + (f" If it does not exist yet, create it from `{template}`." if template != "" else "")
            + " Before you report, update it with what this ticket added or changed (structure, commands, decisions, gotchas) and add a changelog line. Commit it on the ticket branch. The report command refuses done when the branch does not change it.\n"
            + (f"The full system plan is `{plan}`. Read the sections that matter for this ticket.\n" if plan != "" else "")
            + (
                f"The big picture (architecture, data flow, glossary, which item builds which component) is `{big_picture}`. Read it if anything in this ticket is unclear.\n"
                if big_picture != ""
                else ""
            )
        )
    cypress_path = to_str(_get(config, "cypress_path"))
    cypress_block = cypress_prompt_block(cypress_path, key, ghpr, report)
    done_line = (
        f'{report} --status done --pr <pull request url> --test-cmd "<the same command>"\n'
        if cypress_path == ""
        else f'{report} --status done --pr <pull request url> --test-cmd "<the same command>" --cypress-cmd "<cypress command>" --cypress-pr <cypress pull request url>\n'
        f'{report} --status done --pr <pull request url> --test-cmd "<the same command>" --cypress-skip "<why it cannot be fully tested in a browser>"\n'
    )
    prompt = (
        f"Work ticket {key}.\n\n"
        f"Summary: {summary}\n\n"
        f"Description:\n{description}\n"
        + dependency_line
        + blocks["bug"]
        + work_item_block
        + document_block
        + skill_block
        + attachment_block
        + previous_block
        + chat_block
        + review_block
        + f"\nRead {skill} and follow it. Work only in this checkout. It is a worktree for this ticket, not the main project directory. The branch name is {key}. The pull request base is {base}.\n\n"
        + f"Open the pull request with `{ghpr}` from this checkout. It finds the host (GitHub or Bitbucket) and the credentials from the checkout's origin URL. Do not call a host's API by hand, do not print the origin URL, and never copy a token into a file, a commit, a pull request or a note.\n\n"
        + cypress_block
        + f'\nAnything you start that keeps running after its command returns (a browser or Chrome session, a dev server, a watcher), register as soon as it starts: `{resource} --pid <pid> --label "<what it is>"`. Leave browser profiles and temp files in $TMPDIR, which is this run\'s own folder. Close what you can before you report. After the ticket leaves In progress the runner stops what you registered and anything using that folder. Register only processes you started.\n'
        + f"\nBrowser check: if this ticket changes anything a browser shows or runs (pages, components, styles, client code, the endpoints they call), open it in Chrome before you report, using the `chrome-devtools` MCP server (`--headless --isolated`). Follow the Browser check section of {skill}. Start the app with the run command from the project skill, register the server, go through every screen and flow the ticket touches, and read the console and the network log. Fix every console error, uncaught exception, failed request and 4xx/5xx response, then check again. Do not report done until a clean pass. Put what you checked under `## Browser check` in the pull request body. If the chrome-devtools tools are not available, report need_help and say so.\n"
        + "\nRun the tests that prove this ticket. Then report. The report script runs your test command itself and stores the output on the ticket. A non-zero exit is not done. "
        + (
            "This project auto-approves. When the report is accepted, the pull request is merged and the ticket is marked done. It does not wait for a review.\n\n"
            if _truthy(config.get("auto_approve"))
            else "Reporting done moves the ticket to In review until the pull request is approved.\n\n"
        )
        + done_line
        + f'{report} --status need_help --note "<blocked on; what you tried; the exact error; what would unblock it; what is pushed>"\n\n'
        + "Do not start another ticket. Do not edit the ticket-runner app unless this ticket asks for that.\n"
    )

    argv = [
        to_str(config.get("agent_bin")),
        "--workspace",
        to_str(config.get("repo_path")),
        "--add-dir",
        app,
        "-p",
        "--output-format",
        "stream-json",
        "--force",
        "--trust",
        # Loads MCP servers without a prompt, so chrome-devtools can drive a browser for the browser check.
        "--approve-mcps",
        "--sandbox",
        "disabled",
        prompt,
    ]
    if cypress_path != "":
        # Before the prompt, with the other --add-dir.
        argv[5:5] = ["--add-dir", cypress_path]
    return argv


def _truthy(value: Any) -> bool:
    """!empty($value)."""
    return not (value is None or value is False or value == 0 or value == "" or value == "0" or value == [] or value == {})


def command_output(command: str, seconds: int) -> str:
    """Run a shell command and return its stdout. Raises when it does not finish within seconds.

    Like the PHP (proc_get_status), this waits for the shell to exit, not for its output to close: a
    process the command starts in the background (`... & echo $!`) can keep the output open for its whole
    life. The output goes to a temp file for that reason, not to a pipe."""
    import tempfile

    with tempfile.TemporaryFile() as out:
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            raise RuntimeError("Could not start the agent.") from None
        try:
            process.wait(timeout=max(1, seconds))
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise RuntimeError("The agent start did not return.") from None
        out.seek(0)
        return out.read().decode("utf-8", errors="replace")


def ticket_chat_prompt(key: str, with_path: bool = True) -> str:
    """The saved conversation, so a stopped ticket continues instead of starting over. with_path=False leaves
    out the log file's server path (briefs for agents on other machines)."""
    try:
        from .runner import ticket_agent_file, ticket_chat_entries
    except ImportError:
        # PHP: function_exists() is false when runner.php is not loaded.
        return ""
    path = ticket_agent_file(key, "log")
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            raw = fh.read()
    except OSError:
        return ""
    if trim(raw) == "":
        return ""
    lines: list[str] = []
    for entry in ticket_chat_entries(raw):
        if _get(entry, "role") == "you":
            continue
        text = trim(to_str(_get(entry, "text")))
        if text == "":
            continue
        if len(text.encode()) > 2000:
            text = _cut_bytes(text, 2000) + "..."
        role = to_str(_get(entry, "role"))
        label = "Agent" if role == "agent" else ("Tool" if role == "tool" else "Note")
        lines.append(label + ": " + text)
    if not lines:
        return ""
    omitted = False
    while lines and len("\n\n".join(lines).encode()) > 16000:
        lines.pop(0)
        omitted = True
    if not lines:
        return ""
    body = "\n\n".join(lines)
    if omitted:
        body = "Earlier messages were omitted. Continue from the latest part:\n\n" + body
    where = f" The full log is {path}." if with_path else ""
    return (
        f"\nEarlier conversation for this ticket. Continue from it. Do not start the ticket over.{where}\n\n"
        + wrap_untrusted("conversation", body, author="earlier agents and people")
        + "\n"
    )


def agent_shell(config: dict, ticket: dict) -> str:
    argv = agent_command(config, ticket)
    tmp_dir = to_str(_get(config, "tmp_dir"))
    return (
        "cd " + shlex.quote(to_str(config.get("repo_path")))
        + " && env -u GH_TOKEN"
        # Its own temp folder: browsers and tools it starts keep their files there, which marks them as this run's.
        + (" TMPDIR=" + shlex.quote(tmp_dir) if tmp_dir != "" else "")
        + " nohup " + " ".join(shlex.quote(a) for a in argv)
        + " >> " + shlex.quote(to_str(config.get("log_path")))
        + " 2>&1 < /dev/null & echo $!"
    )


def start_agent(config: dict, ticket: dict) -> int:
    install_skill_rule(config)
    for path in (config["pid_path"], config["log_path"]):
        directory = os.path.dirname(to_str(path))
        if not os.path.isdir(directory):
            try:
                os.makedirs(directory, mode=0o700, exist_ok=True)
            except OSError:
                raise RuntimeError("Could not store the agent log.") from None
    marker = "[" + now_iso() + "] " + to_str(_get(ticket, "ticket_key")) + " started\n"
    try:
        with open(config["log_path"], "a", encoding="utf-8") as fh:
            fh.write(marker)
    except OSError:
        raise RuntimeError("Could not store the agent log.") from None
    output = command_output(agent_shell(config, ticket), 20)
    pid = to_int(trim(output))
    if pid < 1:
        raise RuntimeError("Cursor agent did not start.")
    with open(config["pid_path"], "w", encoding="utf-8") as fh:
        fh.write(str(pid))
    return pid


def git_run(repo: str, args: list) -> dict:
    """git -C repo args 2>&1. Returns {'code', 'out'} with exec()'s line handling."""
    from .github import exec_lines

    try:
        done = subprocess.run(
            ["git", "-C", repo, *[to_str(a) for a in args]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except OSError:
        return {"code": 127, "out": ""}
    return {"code": done.returncode, "out": "\n".join(exec_lines(done.stdout.decode("utf-8", errors="replace")))}


def git_ok(repo: str, args: list) -> bool:
    return git_run(repo, args)["code"] == 0


def ticket_worktree_path(repo: str, key: str) -> str:
    """A directory outside the project checkout, one per ticket."""
    probe = repo if repo != "" else "."  # PHP realpath('') resolves the working directory.
    root = os.path.realpath(probe) if os.path.exists(probe) else repo
    return data_dir() + "/worktrees/" + hashlib.sha256(root.encode()).hexdigest()[:12] + "/" + _safe_key(key)


def ticket_checkout(repo: str, key: str) -> str:
    if repo == "" or not os.path.isdir(repo):
        return repo
    path = ticket_worktree_path(repo, key)
    return path if os.path.isdir(path) else repo


def prepare_ticket_worktree(repo: str, base: str, key: str) -> str:
    if not os.path.isdir(repo):
        raise RuntimeError("The project directory was not found.")
    path = ticket_worktree_path(repo, key)
    if os.path.isdir(path) and git_ok(path, ["rev-parse", "--is-inside-work-tree"]):
        return path
    parent = os.path.dirname(path)
    if not os.path.isdir(parent):
        try:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        except OSError:
            raise RuntimeError("Could not create the worktree directory.") from None
    git_run(repo, ["worktree", "prune"])
    exists = git_ok(repo, ["rev-parse", "--verify", "--quiet", "refs/heads/" + key])
    if exists:
        head = trim(git_run(repo, ["rev-parse", "--abbrev-ref", "HEAD"])["out"])
        if head == key:
            if trim(git_run(repo, ["status", "--porcelain"])["out"]) != "":
                raise RuntimeError("The project directory is on " + key + " and has uncommitted changes.")
            leave = git_run(repo, ["checkout", base])
            if leave["code"] != 0:
                raise RuntimeError("Could not move the project directory off " + key + ".")
        add = git_run(repo, ["worktree", "add", path, key])
    else:
        add = git_run(repo, ["worktree", "add", "-b", key, path, base])
    if add["code"] != 0:
        raise RuntimeError("Could not create a worktree for " + key + ". " + trim(add["out"]))
    return path


def dirty_directory_ticket_key(note: str) -> str | None:
    """The ticket key named by the dirty-checkout start failure, or None."""
    match = re.search(r"The project directory is on (\S+) and has uncommitted changes\.", note, re.ASCII)
    return None if match is None else match.group(1)


def _split_lines(text: str) -> list[str]:
    """preg_split('/\\R/', $text)."""
    return re.split(r"\r\n|\n|\r|\x0b|\x0c|\x85", text)


def dirty_worktree_paths(repo: str) -> list[str]:
    status = git_run(repo, ["status", "--porcelain", "-uall"])
    if status["code"] != 0:
        return []
    paths = []
    for line in _split_lines(status["out"]):
        if len(line.encode()) < 4:
            continue
        path = line[3:]
        arrow = path.rfind(" -> ")
        if arrow != -1:
            path = path[arrow + 4:]
        path = trim(path)
        if path != "":
            paths.append(path)
    return paths


def branch_changed_paths(repo: str, base: str) -> list[str]:
    diff = git_run(repo, ["diff", "--name-only", base + "...HEAD"])
    if diff["code"] != 0:
        return []
    return [line for line in (trim(raw) for raw in _split_lines(diff["out"])) if line != ""]


_STOP_WORDS = {
    "and", "the", "for", "with", "from", "this", "that", "into", "onto", "not", "but", "are", "was",
    "has", "its", "per", "via", "out", "use", "all", "can", "may", "new", "any", "who", "how", "what",
    "when", "then", "than", "them", "they", "such", "also", "only", "your", "have", "been", "will",
    "must", "without", "rules", "draft", "each", "build", "force",
}


def ticket_path_terms(summary: str) -> list[str]:
    words = re.split(r"[^A-Za-z0-9]+", lower(summary))
    terms: list[str] = []
    for word in words:
        if len(word.encode()) < 3 or word in _STOP_WORDS:
            continue
        terms.append(word)
    return list(dict.fromkeys(terms))


def path_names_other_ticket(path: str, key: str) -> bool:
    found = re.findall(r"\b[A-Za-z][A-Za-z0-9]*-\d+\b", path, re.ASCII)
    if not found:
        return False
    return any(lower(f) != lower(key) for f in found)


def path_belongs_to_ticket(key: str, summary: str, path: str, branch_files: list[str]) -> bool:
    if path_names_other_ticket(path, key):
        return False
    if lower(key) in lower(path):
        return True
    if path in branch_files:
        return True
    segments = re.split(r"[/._-]+", lower(path))
    return any(term in segments for term in ticket_path_terms(summary))


def repair_dirty_ticket_checkout(db: Connection, ticket: dict) -> str:
    """Commit uncommitted paths that belong to the ticket and stash the rest.
    Returns committed, stashed, clear, or an empty string when the checkout was left dirty."""
    key = to_str(_get(ticket, "ticket_key"))
    project_id = to_int(_get(ticket, "project_id", 0))
    project = project_by_id(db, project_id) if project_id > 0 else None
    if key == "" or not isinstance(project, dict):
        return ""
    repo = to_str(_get(project, "directory"))
    base = to_str(_get(project, "base_branch", "main"))
    if repo == "" or not os.path.isdir(repo) or not git_ok(repo, ["rev-parse", "--is-inside-work-tree"]):
        return ""
    head = trim(git_run(repo, ["rev-parse", "--abbrev-ref", "HEAD"])["out"])
    if head != key:
        return ""
    paths = dirty_worktree_paths(repo)
    if not paths:
        return "clear"
    branch_files = branch_changed_paths(repo, "main" if base == "" else base)
    keep: list[str] = []
    drop: list[str] = []
    for path in paths:
        if path_belongs_to_ticket(key, to_str(_get(ticket, "summary")), path, branch_files):
            keep.append(path)
        else:
            drop.append(path)
    if keep:
        if git_run(repo, ["add", "--", *keep])["code"] != 0:
            return ""
        if git_run(repo, ["commit", "-m", key + ": commit work left in the project directory."])["code"] != 0:
            return ""
    if drop:
        stash = git_run(repo, ["stash", "push", "--include-untracked", "-m", "ticket-runner: changes not part of " + key, "--", *drop])
        if stash["code"] != 0:
            return ""
    if dirty_worktree_paths(repo):
        return ""
    return "stashed" if not keep else "committed"


def apply_ticket_worktree(repo: str, base: str, key: str) -> None:
    """Merge the ticket branch into the base branch of the main checkout, then remove the worktree."""
    if not os.path.isdir(repo):
        return
    path = ticket_worktree_path(repo, key)
    has_tree = os.path.isdir(path)
    if has_tree and trim(git_run(path, ["status", "--porcelain"])["out"]) != "":
        raise RuntimeError("The worktree for " + key + " has uncommitted changes.")
    if has_tree:
        remove = git_run(repo, ["worktree", "remove", "--force", path])
        if remove["code"] != 0:
            raise RuntimeError("Could not remove the worktree for " + key + ". " + trim(remove["out"]))
    if not git_ok(repo, ["rev-parse", "--verify", "--quiet", "refs/heads/" + key]):
        return
    if trim(git_run(repo, ["status", "--porcelain"])["out"]) != "":
        raise RuntimeError("The project directory has uncommitted changes, so " + key + " was not applied.")
    if git_run(repo, ["checkout", base])["code"] != 0:
        raise RuntimeError("Could not check out " + base + " to apply " + key + ".")
    merge = git_run(repo, ["merge", "--no-edit", key])
    if merge["code"] != 0:
        git_run(repo, ["merge", "--abort"])
        raise RuntimeError("Could not apply " + key + " onto " + base + ". " + trim(merge["out"]))


def apply_finished_ticket(db: Connection, ticket: dict) -> None:
    project_id = to_int(_get(ticket, "project_id", 0))
    project = project_by_id(db, project_id) if project_id > 0 else None
    if not isinstance(project, dict):
        return
    key = to_str(ticket["ticket_key"])
    directory = to_str(_get(project, "directory"))
    base = to_str(_get(project, "base_branch", "main"))
    # Before the worktree is removed: it holds exactly the code that was merged.
    run_after_merge_commands(db, project, key)
    if directory != "" and os.path.isdir(directory):
        apply_ticket_worktree(directory, base, key)
    cypress = to_str(_get(project, "cypress_directory"))
    if cypress != "" and os.path.isdir(cypress) and cypress != directory:
        if git_ok(cypress, ["rev-parse", "--verify", "--quiet", "refs/heads/" + key]) or os.path.isdir(ticket_worktree_path(cypress, key)):
            apply_ticket_worktree(cypress, base, key)


def record_apply_failure(db: Connection, key: str, message: str) -> None:
    db.execute(
        "UPDATE tickets SET help_note = :note WHERE ticket_key = :key",
        {"note": "The worktree could not be applied: " + message, "key": key},
    )


def bug_prompt_block(ticket: dict) -> str:
    """The ticket this bug is in: what it was for, what it changed, and where its agent log is."""
    bug_of = trim(to_str(_get(ticket, "bug_of")))
    if bug_of == "":
        return ""
    ref = ticket.get("bug_ref")
    if not isinstance(ref, dict):
        return f"\nThis is a bug in ticket {bug_of}, which is no longer on the board.\n"

    def cut(text: str, max_len: int) -> str:
        return _cut_bytes(text, max_len) + "..." if len(text.encode()) > max_len else text

    rkey = to_str(ref["key"])
    block = (
        f"\nThis is a bug in ticket {rkey} ({to_str(ref['summary'])}), status {to_str(ref['status'])}. "
        "Find out what that ticket changed and why before you fix anything, and fix the cause, not the symptom. "
        f"Keep what {rkey} was meant to do working.\n"
    )
    written: list[str] = []
    if trim(to_str(ref["description"])) != "":
        written.append(f"{rkey} description:\n" + cut(trim(to_str(ref["description"])), 3000))
    if trim(to_str(ref["spec"])) != "":
        written.append("Its work item spec (JSON) is stored on that ticket; the parts that matter: " + cut(trim(to_str(ref["spec"])), 4000))
    if ref["commits"]:
        written.append(
            f"Commits on {to_str(ref['base'])} that mention {rkey} (read them with `git show <sha>` in this checkout):\n"
            + "\n".join("- " + c for c in ref["commits"])
        )
    if ref["last_words"]:
        written.append("The last things its agent said:\n" + "\n---\n".join(cut(w, 1500) for w in ref["last_words"]))
    if trim(to_str(ref["help_note"])) != "":
        written.append("Its last note: " + cut(trim(to_str(ref["help_note"])), 1000))
    if trim(to_str(ref["evidence"])) != "":
        written.append("Its test evidence (end):\n" + _tail_bytes(trim(to_str(ref["evidence"])), 1500))
    if written:
        block += "\n" + wrap_untrusted("bug-reference", "\n".join(written), author="the referenced ticket") + "\n"
    if ref["pr_urls"]:
        block += (
            "\nIts pull requests: " + " ".join(ref["pr_urls"])
            + ". For a GitHub one, `gh pr view <url>` and `gh pr diff <url>` show what it changed.\n"
        )
    if ref["log_path"] != "":
        kb = int(math.ceil(to_int(ref["log_bytes"]) / 1024))
        block += (
            f"\nIts agent log is `{ref['log_path']}` ({kb} KB, stream-json, one event per line). "
            "Do not read it whole: search it with grep for the files, errors or decisions you need, and read the end for its final summary.\n"
        )
    return block + f"In the pull request body, name {rkey} and say what in it caused the bug.\n"


def run_after_merge_commands(db: Connection, project: dict, key: str) -> None:
    """Run the project's After merge commands in the ticket's checkout. A failure does not undo the merge:
    it is added to the ticket's note so a person sees it."""
    commands = declared_after_merge_commands(
        [to_str(doc["body"]) for doc in list_project_documents(db, to_int(project["id"]), "skill")]
    )
    if not commands:
        return
    directory = to_str(_get(project, "directory"))
    checkout = "" if directory == "" else ticket_worktree_path(directory, key)
    problems: list[str] = []
    if checkout == "" or not os.path.isdir(checkout):
        problems.append(
            "After merge commands did not run: the checkout for " + key + " is gone. Run them by hand: " + "; ".join(commands)
        )
    else:
        timeout = max(1, to_int(env_value("TEST_TIMEOUT_SECONDS", "600")))
        for command in commands:
            try:
                out = capture_command(checkout, command, timeout)
            except Exception as e:  # noqa: BLE001 - PHP catches Throwable
                problems.append("After merge command failed: " + command + ". " + str(e))
                continue
            if to_int(out["code"]) != 0:
                tail = trim(_tail_bytes(to_str(out["stdout"]) + "\n" + to_str(out["stderr"]), 1500))
                problems.append("After merge command failed (exit " + str(to_int(out["code"])) + "): " + command + "\n" + tail)
    if not problems:
        return
    row = load_ticket(db, key)
    note = trim(to_str(_get(row, "help_note")))
    db.execute(
        "UPDATE tickets SET help_note = :note WHERE ticket_key = :key",
        {"note": trim(note + "\n\n" + "\n\n".join(problems)), "key": key},
    )
