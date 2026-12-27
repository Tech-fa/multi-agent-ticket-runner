"""Finding a browser MCP tool at `trun work` / `trun next` start, and `trun can` automatic vs a person's choice.

Fake agent scripts print the list formats of cursor-agent 2026.12.23, Claude Code 2.1.358 and codex 0.44.0.
The raw list output is never printed: it can hold server addresses with tokens.
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

from typer.testing import CliRunner

from helpers import executable
from trun_cli import adapters, config, gh
from trun_cli.main import app as trun_app

SECRET = "tok_SECRET_browser_list_9f3a"
ADDRESS = f"https://mcp.example.test/sse?token={SECRET}"

CURSOR_LIST_READY = "chrome-devtools: ready\n"
CURSOR_LIST_FAILED = "chrome-devtools: Error: Connection failed\n"
CURSOR_TOOLS = """\
Tools for chrome-devtools (3):
- click (pageId, uid)
- navigate_page (pageId, url)
- take_snapshot (pageId)
"""
CURSOR_TOOLS_NO_CLICK = """\
Tools for notes (2):
- list_notes ()
- read_note (id)
"""
CLAUDE_CONNECTED = f"""\
Checking MCP server health…

chrome-devtools: {ADDRESS} - ✔ Connected
files: npx files - ✘ Failed to connect — ENOENT
"""
CLAUDE_FAILED = """\
Checking MCP server health…

chrome-devtools: npx chrome-devtools-mcp - ✘ Failed to connect — ENOENT
"""
CLAUDE_UNCHECKED = """\
Checking MCP server health…

chrome-devtools: npx chrome-devtools-mcp - - Not checked (folder not trusted; run `claude` here)
"""
CODEX_JSON = json.dumps([
    {"name": "chrome-devtools",
     "transport": {"type": "http", "url": ADDRESS, "command": None, "args": [], "env": None}},
    {"name": "notes", "transport": {"type": "stdio", "command": "notes", "args": [], "env": None}},
])
CODEX_EMPTY = "[]\n"


def _script(bin_dir: Path, name: str, body: str) -> Path:
    return executable(bin_dir / name, "#!/usr/bin/env python3\n" + body)


def cursor_agent(bin_dir: Path, listing: str, tools: str, hang: float = 0) -> Path:
    return _script(bin_dir, "cursor-agent", f"""\
import sys, time
args = sys.argv[1:]
if args == ["--version"]:
    print("cursor-agent 0"); sys.exit(0)
if args[:1] == ["status"]:
    print("Logged in"); sys.exit(0)
time.sleep({hang})
if args[:2] == ["mcp", "list"]:
    sys.stdout.write({listing!r}); sys.exit(0)
if args[:2] == ["mcp", "list-tools"]:
    sys.stdout.write({tools!r}); sys.exit(0)
sys.exit(1)
""")


def claude_agent(bin_dir: Path, listing: str, hang: float = 0, home_listing: str | None = None) -> Path:
    home_listing = listing if home_listing is None else home_listing
    return _script(bin_dir, "claude", f"""\
import os, sys, time
args = sys.argv[1:]
if args == ["--version"]:
    print("claude 0"); sys.exit(0)
if args[:2] == ["auth", "status"]:
    print("Logged in"); sys.exit(0)
time.sleep({hang})
if args[:2] == ["mcp", "list"]:
    home = os.path.expanduser("~")
    text = {home_listing!r} if os.getcwd() == home else {listing!r}
    sys.stdout.write(text); sys.exit(0)
sys.exit(1)
""")


def codex_agent(bin_dir: Path, listing: str, hang: float = 0) -> Path:
    return _script(bin_dir, "codex", f"""\
import sys, time
args = sys.argv[1:]
if args == ["--version"]:
    print("codex 0"); sys.exit(0)
if args[:2] == ["login", "status"]:
    print("Logged in"); sys.exit(0)
time.sleep({hang})
if args[:3] == ["mcp", "list", "--json"] or args[:2] == ["mcp", "list"]:
    sys.stdout.write({listing!r}); sys.exit(0)
sys.exit(1)
""")


def run(*args):
    return CliRunner().invoke(trun_app, list(args), catch_exceptions=False)


def ready(tmp_path, monkeypatch, agent: str) -> list:
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(gh, "gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setenv("TRUN_TOKEN", "tr_x")
    config.update(server="https://t.example", agent=agent, accepted_unattended=True)
    asked = []

    def next_job(self, machine, agent_name, kinds=None, project_id=None, **kw):
        asked.append(kw)
        return None

    monkeypatch.setattr("trun_cli.client.Api.next_job", next_job)
    monkeypatch.setattr("trun_cli.client.Api.projects", lambda self: [{"id": 1, "name": "Test"}])
    monkeypatch.setattr("trun_cli.client.Api.budget", lambda self, project_id: None)
    return asked


def test_parse_each_agents_list_output():
    cursor = adapters.adapter("cursor")
    assert cursor.parse_mcp_servers("openchatcut: Error: Connection failed\nchrome-devtools: ready\n") == [
        ("openchatcut", "failed"), ("chrome-devtools", "ready")]
    assert cursor.parse_mcp_tools(CURSOR_TOOLS) == ["click", "navigate_page", "take_snapshot"]
    claude = adapters.adapter("claude")
    parsed = claude.parse_mcp_servers(CLAUDE_CONNECTED)
    assert ("chrome-devtools", "ready") in parsed and ("files", "failed") in parsed
    assert claude.parse_mcp_servers("No MCP servers configured. Use `claude mcp add` to add a server.\n") == []
    assert ("chrome-devtools", "unchecked") in claude.parse_mcp_servers(CLAUDE_UNCHECKED)
    assert adapters.adapter("codex").parse_mcp_servers(CODEX_EMPTY) == []
    assert adapters.adapter("codex").parse_mcp_servers(CODEX_JSON)[0] == ("chrome-devtools", "listed")
    assert adapters.adapter("codex").parse_mcp_servers("not json") is None


def test_cursor_decides_by_actions_not_only_the_name(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    binary = str(cursor_agent(bindir, "notes: ready\n", CURSOR_TOOLS.replace("chrome-devtools", "notes")))
    assert adapters.detect_browser("cursor", binary) == "notes"
    binary = str(cursor_agent(bindir, "chrome-devtools: ready\n", CURSOR_TOOLS_NO_CLICK))
    assert adapters.detect_browser("cursor", binary) == ""
    binary = str(cursor_agent(bindir, CURSOR_LIST_FAILED, CURSOR_TOOLS))
    assert adapters.detect_browser("cursor", binary) == ""


def test_claude_and_codex_fall_back_to_known_names_when_connected(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    assert adapters.detect_browser("claude", str(claude_agent(bindir, CLAUDE_CONNECTED))) == "chrome-devtools"
    assert adapters.detect_browser("claude", str(claude_agent(bindir, CLAUDE_FAILED))) == ""
    assert adapters.detect_browser("codex", str(codex_agent(bindir, CODEX_JSON))) == "chrome-devtools"
    assert adapters.detect_browser("codex", str(codex_agent(bindir, CODEX_EMPTY))) == ""
    unnamed = json.dumps([{"name": "notes", "transport": {"type": "stdio", "command": "notes"}}])
    assert adapters.detect_browser("codex", str(codex_agent(bindir, unnamed))) == ""


def test_claude_retries_from_home_when_the_folder_is_not_trusted(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    work = tmp_path / "untrusted"
    work.mkdir()
    binary = str(claude_agent(bindir, CLAUDE_UNCHECKED, home_listing=CLAUDE_CONNECTED))
    assert adapters.detect_browser("claude", binary, cwd=str(work)) == "chrome-devtools"


def test_a_hanging_list_command_is_no_browser(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setattr(adapters, "BROWSER_CHECK_SECONDS", 0.4)
    binary = str(cursor_agent(bindir, CURSOR_LIST_READY, CURSOR_TOOLS, hang=5))
    started = time.monotonic()
    assert adapters.detect_browser("cursor", binary, timeout=0.4) == ""
    assert time.monotonic() - started < 3


def test_work_finds_cursor_chrome_devtools_and_sends_can(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    cursor_agent(bindir, CURSOR_LIST_READY, CURSOR_TOOLS)
    asked = ready(tmp_path, monkeypatch, "cursor")
    out = run("work", "--once", "-y")
    assert out.exit_code == 0, out.output
    assert "Browser tests: yes (found chrome-devtools)." in out.output
    assert asked and asked[0].get("can") == ["browser"]
    assert SECRET not in out.output and ADDRESS not in out.output


def test_work_says_no_when_there_is_no_browser_or_the_list_fails(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    asked = ready(tmp_path, monkeypatch, "claude")
    claude_agent(bindir, "No MCP servers configured. Use `claude mcp add` to add a server.\n")
    out = run("work", "--once", "-y")
    assert out.exit_code == 0, out.output
    assert "Browser tests: no." in out.output and 'trun can browser' in out.output
    assert asked[-1].get("can") in (None, [])

    claude_agent(bindir, CLAUDE_FAILED)
    out = run("work", "--once", "-y")
    assert "Browser tests: no." in out.output

    (bindir / "claude").write_text("#!/bin/sh\necho not-understood\nexit 0\n")
    (bindir / "claude").chmod((bindir / "claude").stat().st_mode | stat.S_IXUSR)
    out = run("work", "--once", "-y")
    assert out.exit_code == 0 and "Browser tests: no." in out.output

    (bindir / "claude").write_text("#!/bin/sh\nexit 2\n")
    (bindir / "claude").chmod((bindir / "claude").stat().st_mode | stat.S_IXUSR)
    out = run("work", "--once", "-y")
    assert out.exit_code == 0 and "Browser tests: no." in out.output


def test_work_still_starts_when_the_list_command_hangs(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    claude_agent(bindir, CLAUDE_CONNECTED, hang=8)
    asked = ready(tmp_path, monkeypatch, "claude")
    monkeypatch.setattr(adapters, "BROWSER_CHECK_SECONDS", 0.4)
    started = time.monotonic()
    out = run("work", "--once", "-y")
    assert out.exit_code == 0, out.output
    assert time.monotonic() - started < 4
    assert "Browser tests: no." in out.output
    assert asked and asked[0].get("can") in (None, [])


def test_a_persons_choice_wins_and_auto_goes_back(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    cursor_agent(bindir, CURSOR_LIST_READY, CURSOR_TOOLS)
    asked = ready(tmp_path, monkeypatch, "cursor")

    assert run("can", "--none").exit_code == 0
    out = run("work", "--once", "-y")
    assert "Browser tests: no." in out.output
    assert asked[-1].get("can") in (None, [])

    asked.clear()
    assert run("can", "browser").exit_code == 0
    # Even with a browser tool, a manual desktop-only list is used as it is: skip the check.
    assert run("can", "desktop").exit_code == 0
    out = run("work", "--once", "-y")
    assert asked[-1].get("can") == ["desktop"]
    assert "found chrome-devtools" not in out.output

    asked.clear()
    assert run("can", "browser").exit_code == 0
    out = run("work", "--once", "-y")
    assert "Browser tests: yes." in out.output
    assert asked[-1].get("can") == ["browser"]

    asked.clear()
    assert run("can", "--auto").exit_code == 0 and "can" not in config.load()
    out = run("work", "--once", "-y")
    assert "Browser tests: yes (found chrome-devtools)." in out.output
    assert asked[-1].get("can") == ["browser"]
    shown = run("can")
    assert "found by itself" in shown.output and "chrome-devtools" in shown.output


def test_list_output_addresses_and_tokens_are_never_printed_or_sent(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    claude_agent(bindir, CLAUDE_CONNECTED)
    asked = ready(tmp_path, monkeypatch, "claude")
    out = run("work", "--once", "-y")
    assert out.exit_code == 0, out.output
    assert SECRET not in out.output and ADDRESS not in out.output
    assert asked and asked[0].get("can") == ["browser"]
    dumped = json.dumps(asked)
    assert SECRET not in dumped and ADDRESS not in dumped
    shown = run("can")
    assert SECRET not in shown.output and ADDRESS not in shown.output

    cursor_agent(bindir, f"chrome-devtools: ready\nleaky: {ADDRESS}\n", CURSOR_TOOLS)
    config.update(agent="cursor")
    asked.clear()
    out = run("work", "--once", "-y")
    # Unparsed extra line makes Cursor's list "not understood"? The leaky line has a colon, so it is parsed
    # as a server. Either way the address must not appear.
    assert SECRET not in out.output and ADDRESS not in out.output
    assert SECRET not in json.dumps(asked)


def test_next_also_sends_found_browser(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    cursor_agent(bindir, CURSOR_LIST_READY, CURSOR_TOOLS)
    asked = ready(tmp_path, monkeypatch, "cursor")
    monkeypatch.setattr("trun_cli.main.read_budget", lambda api, project_id: None)
    out = run("next")
    assert out.exit_code == 0, out.output
    assert asked and asked[0].get("can") == ["browser"]
    assert SECRET not in out.output
