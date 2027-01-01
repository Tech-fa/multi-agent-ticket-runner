"""One adapter per coding agent: how to start it headless with the brief, and how to read its output stream into
chat lines (for the board's chat view) and token usage.

The flags were checked against the installed CLIs' --help on 2026-12-16 (Claude Code 2.1.349, cursor-agent
2026.12.14, codex-cli 0.44.0) and against Grok Build's headless guide (stream-json, --always-approve, --trust).
The output formats are pinned by the fixtures in tests/fixtures (see the README there for which are real
recordings). The default flags can be replaced per agent in config.toml ([agents.<name>] flags = [...]);
extra arguments go in args = [...].

Chat lines sent to the server are JSON lines the chat view understands:
  {"type":"assistant","message":{"content":[{"type":"text","text":...}]}}   -> the agent's words
  {"type":"tool_call","tool_call":{"<name>ToolCall":{"args":{...}}}}       -> a tool line
  {"type":"result","result":...}                                            -> the final answer
or plain text, shown as a note.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import limits
from .log_scrub import scrub_host_paths

USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
MAX_ARG_PROMPT = 100_000  # longer briefs are passed as "read brief.md" (argv limits)
BROWSER_CHECK_SECONDS = 15.0  # `trun work` / `trun next`: ask the agent for its MCP servers, then stop
KNOWN_BROWSER_SERVERS = ("chrome-devtools", "playwright")
_OPEN_PAGE = re.compile(r"(navigate|new[_-]?page|open[_-]?page|goto)", re.I)
_CLICK = re.compile(r"(^|[_-])click$", re.I)
_GROK_VERSION = re.compile(r"^grok\s+\S+", re.I)
_NOT_SIGNED_IN = re.compile(
    r"not signed in|not logged in|please (?:sign|log) in|authentication required|"
    r"failed to authenticate|login required|unauthenticated",
    re.I,
)
_SIGNED_IN = re.compile(r"logged in|signed in|authenticated", re.I)
SIGN_IN_HINT = {
    "claude": "claude auth login",
    "grok": "grok login",
    "codex": "codex login",
    "cursor": "cursor-agent login",
}


def _loads(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def assistant_line(text: str) -> str:
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


def tool_line(name: str, args: Any) -> str:
    return json.dumps({"type": "tool_call", "tool_call": {name + "ToolCall": {"args": args if isinstance(args, dict) else {}}}})


def result_line(text: str) -> str:
    return json.dumps({"type": "result", "result": text})


def _short_args(args: Any) -> dict:
    """Tool arguments for the chat line: only the field the chat view shows, so file contents stay local."""
    if not isinstance(args, dict):
        return {}
    for key in ("command", "cmd", "path", "file_path", "target_file", "pattern", "url"):
        value = args.get(key)
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        if isinstance(value, str) and value:
            cleaned = scrub_host_paths(value)
            return {"command" if key in ("command", "cmd") else "path": cleaned[:500]}
    return {}


class Adapter:
    name = ""
    bins: tuple[str, ...] = ()
    default_flags: list[str] = []
    verified = ""

    def __init__(self) -> None:
        self.usage: dict[str, Any] = {k: 0 for k in USAGE_KEYS}
        self.usage.update({"cost_usd": None, "model": "", "source": "unavailable"})
        self.limit: limits.UsageLimit | None = None

    # --- the command ----------------------------------------------------------------------------------------

    def find_bin(self, configured: str = "") -> str | None:
        if configured:
            path = Path(configured).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
            return shutil.which(configured) or None
        for name in self.bins:
            found = shutil.which(name)
            if found:
                return found
        return None

    def argv(self, binary: str, prompt: str, flags: list[str] | None = None, extra: list[str] | None = None) -> list[str]:
        raise NotImplementedError

    sign_in: tuple[str, ...] = ()
    sign_in_prefixes: tuple[str, ...] = ()

    def env(self, base: dict | None = None) -> dict[str, str]:
        """The variables this agent needs to sign in, copied from the person's environment."""
        source = os.environ if base is None else base
        out: dict[str, str] = {}
        for name, value in source.items():
            key = str(name)
            if key == "TRUN_TOKEN":
                continue
            if key in self.sign_in or key.startswith(self.sign_in_prefixes):
                out[key] = str(value)
        return out

    def temp_env(self, tmp: Path) -> dict[str, str]:
        """The variables, besides `workspace.temp_env`, that keep this agent's temp files in the job's own folder.
        Set them after `env()`, which can copy the person's own value."""
        return {}

    def state_dirs(self) -> list[Path]:
        """Folders this agent writes for sign-in and session state. The sandbox allows writes here."""
        return [Path.home() / f".{self.name}"]

    def no_write_dirs(self) -> list[Path]:
        """State subfolders a job must not write (the program itself, downloads)."""
        return []

    def sign_in_command(self) -> str:
        return SIGN_IN_HINT.get(self.name, self.name + " login")

    def sign_in_argv(self, binary: str) -> list[str] | None:
        """A no-token command that reports whether this agent is signed in, or None when it has none."""
        return None

    # --- MCP servers (browser check at start; list commands only, never a prompt) -----------------------------

    def mcp_list_argv(self, binary: str) -> list[str]:
        raise NotImplementedError

    def mcp_tools_argv(self, binary: str, server: str) -> list[str] | None:
        """The command that lists one server's actions, or None when this agent cannot."""
        return None

    def parse_mcp_servers(self, text: str) -> list[tuple[str, str]] | None:
        """[(name, status)] with status ready, failed, unchecked or listed. None: output not understood."""
        raise NotImplementedError

    def parse_mcp_tools(self, text: str) -> list[str] | None:
        """Action names, or None when the output is not understood."""
        return None

    def mcp_retry_from_home(self, servers: list[tuple[str, str]]) -> bool:
        """Claude does not health-check user servers in a folder it does not trust."""
        return False

    # --- the output -----------------------------------------------------------------------------------------

    def feed(self, line: str) -> list[str]:
        """One line of the agent's stdout -> chat lines to upload (maybe none). Updates self.usage."""
        raise NotImplementedError

    def usage_so_far(self) -> dict:
        return dict(self.usage)


class ClaudeAdapter(Adapter):
    """Claude Code: `claude -p <brief> --output-format stream-json --verbose --permission-mode bypassPermissions`.

    Usage: each assistant event carries message.usage (input_tokens, output_tokens, cache_read_input_tokens,
    cache_creation_input_tokens); one message can come as several events with the same message.id, so the last
    one per id counts. The final `result` event has the run's totals: modelUsage (per model, includes subagents)
    or usage, and total_cost_usd. When it arrives it replaces the running sum."""

    name = "claude"
    bins = ("claude",)
    sign_in = ("ANTHROPIC_API_KEY",)
    sign_in_prefixes = ("CLAUDE_",)
    default_flags = ["--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions"]
    verified = "claude 2.1.349 --help: -p/--print, --output-format stream-json, --verbose, --permission-mode bypassPermissions"

    def temp_env(self, tmp: Path) -> dict[str, str]:
        # The Bash tool keeps its files in /tmp/claude-<uid> and ignores TMPDIR; the sandbox blocks that folder.
        return {"CLAUDE_CODE_TMPDIR": str(tmp)}

    def sign_in_argv(self, binary: str) -> list[str] | None:
        return [binary, "auth", "status", "--text"]

    def __init__(self) -> None:
        super().__init__()
        self._messages: dict[str, dict] = {}
        self._models: dict[str, int] = {}
        self._final = False

    def argv(self, binary: str, prompt: str, flags: list[str] | None = None, extra: list[str] | None = None) -> list[str]:
        return [binary, "-p", prompt, *(self.default_flags if flags is None else flags), *(extra or [])]

    def mcp_list_argv(self, binary: str) -> list[str]:
        return [binary, "mcp", "list"]

    def parse_mcp_servers(self, text: str) -> list[tuple[str, str]] | None:
        return _parse_claude_mcp_list(text)

    def mcp_retry_from_home(self, servers: list[tuple[str, str]]) -> bool:
        return any(status == "unchecked" for _, status in servers)

    def feed(self, line: str) -> list[str]:
        event = _loads(line)
        if event is None:
            return [line.rstrip("\n")] if line.strip() else []
        kind = event.get("type")
        out: list[str] = []
        found = limits.claude_from_event(event)
        if found is not None:
            if self.limit is None:
                self.limit = found
            elif self.limit.resets_at is None and found.resets_at is not None:
                self.limit.resets_at = found.resets_at
        if kind == "system" and event.get("subtype") == "init":
            model = str(event.get("model") or "")
            if model and not self.usage["model"]:
                self.usage["model"] = model
            return []
        if kind == "rate_limit_event" or (kind == "system" and event.get("subtype") == "api_retry"):
            return []
        if kind == "assistant":
            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            self._count_message(message)
            texts = []
            for part in message.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and str(part.get("text") or "").strip():
                    texts.append(str(part["text"]))
                elif part.get("type") == "tool_use":
                    out.append(tool_line(str(part.get("name") or "Tool"), _short_args(part.get("input"))))
            program_error = bool(event.get("is_api_error_message") or event.get("error"))
            if texts:
                joined = "\n".join(texts)
                # A message the program wrote for an error is a note, not the model's work.
                out.insert(0, joined if program_error else assistant_line(joined))
            return out
        if kind == "result":
            self._count_result(event)
            text = str(event.get("result") or "").strip()
            return [result_line(text)] if text else []
        return []  # user (tool results), system, stream events: kept local in agent.log

    def _count_message(self, message: dict) -> None:
        usage = message.get("usage")
        if not isinstance(usage, dict) or self._final:
            return
        model = str(message.get("model") or "")
        if model.startswith("<"):  # "<synthetic>": no API call
            return
        mid = str(message.get("id") or len(self._messages))
        self._messages[mid] = {
            "input_tokens": _int(usage.get("input_tokens")),
            "output_tokens": _int(usage.get("output_tokens")),
            "cache_read_tokens": _int(usage.get("cache_read_input_tokens")),
            "cache_write_tokens": _int(usage.get("cache_creation_input_tokens")),
        }
        if model:
            self._models[model] = self._models.get(model, 0) + 1
            self.usage["model"] = max(self._models, key=lambda m: self._models[m])
        for key in USAGE_KEYS:
            self.usage[key] = sum(m[key] for m in self._messages.values())
        self.usage["source"] = "measured"

    def _count_result(self, event: dict) -> None:
        model_usage = event.get("modelUsage")
        totals = None
        if isinstance(model_usage, dict) and model_usage:
            totals = {k: 0 for k in USAGE_KEYS}
            best, best_out = "", -1
            for model, u in model_usage.items():
                if not isinstance(u, dict):
                    continue
                totals["input_tokens"] += _int(u.get("inputTokens"))
                totals["output_tokens"] += _int(u.get("outputTokens"))
                totals["cache_read_tokens"] += _int(u.get("cacheReadInputTokens"))
                totals["cache_write_tokens"] += _int(u.get("cacheCreationInputTokens"))
                if _int(u.get("outputTokens")) > best_out:
                    best, best_out = str(model), _int(u.get("outputTokens"))
            if best:
                self.usage["model"] = best
        elif isinstance(event.get("usage"), dict):
            u = event["usage"]
            totals = {"input_tokens": _int(u.get("input_tokens")), "output_tokens": _int(u.get("output_tokens")),
                      "cache_read_tokens": _int(u.get("cache_read_input_tokens")),
                      "cache_write_tokens": _int(u.get("cache_creation_input_tokens"))}
        if totals is not None and (sum(totals.values()) > 0 or self.usage["source"] == "unavailable"):
            # A session that made no API call (an auth failure) has all zeros: that is still a measurement.
            for key in USAGE_KEYS:
                self.usage[key] = max(totals[key], 0)
            self.usage["source"] = "measured"
            self._final = True
        cost = event.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
            self.usage["cost_usd"] = float(cost)


class CursorAdapter(Adapter):
    """Cursor: `cursor-agent -p --force --output-format stream-json <brief>` (the binary is also installed as
    `agent`). --force runs commands without asking; --trust skips the workspace trust prompt.

    Usage: the final `result` event carries usage {inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens}
    (recorded from cursor-agent 2026.12.14). Older versions had none: the run is then "usage unavailable"."""

    name = "cursor"
    bins = ("cursor-agent", "agent")
    sign_in = ("CURSOR_API_KEY",)
    default_flags = ["--force", "--trust", "--output-format", "stream-json"]
    verified = "cursor-agent 2026.12.14 --help: -p/--print, --output-format stream-json, -f/--force, --trust"

    def sign_in_argv(self, binary: str) -> list[str] | None:
        return [binary, "status"]

    def argv(self, binary: str, prompt: str, flags: list[str] | None = None, extra: list[str] | None = None) -> list[str]:
        return [binary, "-p", *(self.default_flags if flags is None else flags), *(extra or []), prompt]

    def mcp_list_argv(self, binary: str) -> list[str]:
        return [binary, "mcp", "list"]

    def mcp_tools_argv(self, binary: str, server: str) -> list[str] | None:
        return [binary, "mcp", "list-tools", server]

    def parse_mcp_servers(self, text: str) -> list[tuple[str, str]] | None:
        return _parse_cursor_mcp_list(text)

    def parse_mcp_tools(self, text: str) -> list[str] | None:
        return _parse_cursor_mcp_tools(text)

    def feed(self, line: str) -> list[str]:
        event = _loads(line)
        if event is None:
            return [line.rstrip("\n")] if line.strip() else []
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            if event.get("model"):
                self.usage["model"] = str(event["model"])
            return []
        if kind == "assistant":
            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            texts = [str(p.get("text") or "") for p in message.get("content") or [] if isinstance(p, dict) and p.get("type") == "text"]
            text = "\n".join(t for t in texts if t.strip())
            return [assistant_line(text)] if text else []
        if kind == "tool_call" and event.get("subtype") == "started":
            call = event.get("tool_call") if isinstance(event.get("tool_call"), dict) else {}
            for name, body in call.items():
                if name.endswith("ToolCall") and isinstance(body, dict):
                    return [tool_line(name[: -len("ToolCall")], _short_args(body.get("args")))]
            return []
        if kind == "result":
            usage = event.get("usage")
            if isinstance(usage, dict):
                self.usage.update({
                    "input_tokens": _int(usage.get("inputTokens", usage.get("input_tokens"))),
                    "output_tokens": _int(usage.get("outputTokens", usage.get("output_tokens"))),
                    "cache_read_tokens": _int(usage.get("cacheReadTokens", usage.get("cache_read_tokens"))),
                    "cache_write_tokens": _int(usage.get("cacheWriteTokens", usage.get("cache_write_tokens"))),
                    "source": "measured",
                })
            text = str(event.get("result") or "").strip()
            return [result_line(text)] if text else []
        return []  # thinking deltas, the echoed prompt, tool results


def grok_home() -> Path:
    value = os.environ.get("GROK_HOME", "").strip()
    return Path(value).expanduser() if value else Path.home() / ".grok"


class GrokAdapter(CursorAdapter):
    """Grok Build: `grok -p <brief> --always-approve --trust --output-format stream-json`.

    Headless stream-json matches the Cursor-shaped events trun already reads: assistant text, tool_call
    started, and a final result with usage {inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens}.
    A failed run writes no result line. --always-approve turns permission prompts off; --trust skips the
    folder-trust prompt on a fresh clone."""

    name = "grok"
    bins = ("grok",)
    sign_in = ("XAI_API_KEY", "GROK_CODE_XAI_API_KEY", "CURSOR_API_KEY", "GROK_HOME")
    sign_in_prefixes = ("GROK_",)
    default_flags = ["--always-approve", "--trust", "--output-format", "stream-json"]
    verified = ("Grok Build headless guide: -p/--single, --output-format stream-json, --always-approve, --trust; "
                "result.usage uses inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens")

    def find_bin(self, configured: str = "") -> str | None:
        found = super().find_bin(configured)
        if found or configured:
            return found
        for candidate in (grok_home() / "bin" / "grok", grok_home() / "bin" / "agent-host",
                          Path.home() / ".grok" / "bin" / "agent-host"):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def argv(self, binary: str, prompt: str, flags: list[str] | None = None, extra: list[str] | None = None) -> list[str]:
        return [binary, "-p", prompt, *(self.default_flags if flags is None else flags), *(extra or [])]

    def state_dirs(self) -> list[Path]:
        return [grok_home()]

    def no_write_dirs(self) -> list[Path]:
        home = grok_home()
        return [home / "bin", home / "downloads"]

    def sign_in_argv(self, binary: str) -> list[str] | None:
        # The Grok Build guide documents `grok login` and `~/.grok/auth.json`, not a status command.
        # A bare word such as `status` can be taken as a prompt and spend tokens.
        return None

    def mcp_list_argv(self, binary: str) -> list[str]:
        return [binary, "mcp", "list", "--json"]

    def mcp_tools_argv(self, binary: str, server: str) -> list[str] | None:
        return [binary, "mcp", "list-tools", server]

    def parse_mcp_servers(self, text: str) -> list[tuple[str, str]] | None:
        parsed = _parse_codex_mcp_list(text)
        if parsed is not None:
            return parsed
        return _parse_cursor_mcp_list(text)

    def parse_mcp_tools(self, text: str) -> list[str] | None:
        return _parse_cursor_mcp_tools(text)

    def feed(self, line: str) -> list[str]:
        event = _loads(line)
        if event is None:
            return [line.rstrip("\n")] if line.strip() else []
        found = limits.grok_from_event(event)
        if found is not None:
            self.limit = found
        if event.get("type") == "error":
            text = str(event.get("message") or "").strip()
            return [text] if text else []
        if event.get("type") == "tool_call" and event.get("subtype") == "started":
            call = event.get("tool_call") if isinstance(event.get("tool_call"), dict) else {}
            body = call.get("function")
            if isinstance(body, dict):
                args: dict[str, Any] = {}
                raw = body.get("arguments")
                if isinstance(raw, str) and raw.strip():
                    try:
                        loaded = json.loads(raw)
                    except ValueError:
                        loaded = None
                    if isinstance(loaded, dict):
                        args = loaded
                elif isinstance(raw, dict):
                    args = raw
                return [tool_line(str(body.get("name") or "Tool"), _short_args(args))]
        return super().feed(line)


class CodexAdapter(Adapter):
    """Codex: `codex exec --json --dangerously-bypass-approvals-and-sandbox <brief>`.

    Usage: `turn.completed` events carry usage {input_tokens, cached_input_tokens, output_tokens} for that turn
    (summed over the turns). OpenAI counts cached tokens inside input_tokens; trun stores them apart, like
    Claude's: input = input_tokens - cached_input_tokens, cache_read = cached_input_tokens. The older
    `token_count` event ({"msg": {"type": "token_count", "info": {"total_token_usage": ...}}}) holds running
    totals and is read the same way."""

    name = "codex"
    bins = ("codex",)
    sign_in = ("OPENAI_API_KEY",)
    sign_in_prefixes = ("CODEX_",)
    default_flags = ["--json", "--dangerously-bypass-approvals-and-sandbox"]
    verified = "codex-cli 0.44.0 exec --help: --json, --dangerously-bypass-approvals-and-sandbox"

    def sign_in_argv(self, binary: str) -> list[str] | None:
        return [binary, "login", "status"]

    def __init__(self) -> None:
        super().__init__()
        self._turns: list[dict] = []
        self._total: dict | None = None

    def argv(self, binary: str, prompt: str, flags: list[str] | None = None, extra: list[str] | None = None) -> list[str]:
        return [binary, "exec", *(self.default_flags if flags is None else flags), *(extra or []), prompt]

    def mcp_list_argv(self, binary: str) -> list[str]:
        return [binary, "mcp", "list", "--json"]

    def parse_mcp_servers(self, text: str) -> list[tuple[str, str]] | None:
        return _parse_codex_mcp_list(text)

    def _set(self, u: dict) -> dict:
        cached = _int(u.get("cached_input_tokens"))
        return {"input_tokens": max(0, _int(u.get("input_tokens")) - cached), "output_tokens": _int(u.get("output_tokens")),
                "cache_read_tokens": cached, "cache_write_tokens": 0}

    def _apply(self) -> None:
        if self._total is not None:
            totals = self._total
        else:
            totals = {k: sum(t[k] for t in self._turns) for k in USAGE_KEYS}
        self.usage.update(totals)
        self.usage["source"] = "measured"

    def feed(self, line: str) -> list[str]:
        event = _loads(line)
        if event is None:
            return [line.rstrip("\n")] if line.strip() else []
        kind = str(event.get("type") or "")
        msg = event.get("msg") if isinstance(event.get("msg"), dict) else None
        if msg is not None:  # the older event shape
            if msg.get("type") == "token_count" and isinstance(msg.get("info"), dict):
                total = msg["info"].get("total_token_usage")
                if isinstance(total, dict):
                    self._total = self._set(total)
                    self._apply()
                return []
            if msg.get("type") == "agent_message" and msg.get("message"):
                return [assistant_line(str(msg["message"]))]
            if msg.get("type") == "exec_command_begin":
                return [tool_line("shell", _short_args({"command": msg.get("command")}))]
            return []
        if kind == "turn.completed" and isinstance(event.get("usage"), dict):
            self._turns.append(self._set(event["usage"]))
            self._apply()
            return []
        if kind in ("item.completed", "item.started"):
            item = event.get("item") if isinstance(event.get("item"), dict) else {}
            itype = str(item.get("type") or item.get("item_type") or "")
            if kind == "item.completed" and itype in ("agent_message", "assistant_message"):
                text = str(item.get("text") or "").strip()
                return [assistant_line(text)] if text else []
            if kind == "item.started" and itype == "command_execution":
                return [tool_line("shell", _short_args({"command": item.get("command")}))]
            if kind == "item.completed" and itype == "file_change":
                paths = [scrub_host_paths(str(c.get("path"))) for c in item.get("changes") or [] if isinstance(c, dict)]
                return [tool_line("edit", {"path": ", ".join(paths)[:500]})] if paths else []
            if kind == "item.completed" and itype == "error":
                text = str(item.get("message") or "").strip()
                found = limits.codex_from_text(text)
                if found is not None:
                    self.limit = found
                return [("Codex error: " + text)] if text else []
            return []
        if kind in ("error", "turn.failed"):
            err = event.get("error") if isinstance(event.get("error"), dict) else {}
            text = str(event.get("message") or err.get("message") or "").strip()
            found = limits.codex_from_text(text)
            if found is not None:
                self.limit = found
            return [("Codex error: " + text)] if text else []
        return []


ADAPTERS: dict[str, type[Adapter]] = {
    "claude": ClaudeAdapter, "grok": GrokAdapter, "cursor": CursorAdapter, "codex": CodexAdapter,
}

_OUTPUT_ADAPTERS = {
    "claude": ClaudeAdapter,
    "grok": GrokAdapter,
    "cursor": CursorAdapter,
    "codex": CodexAdapter,
}


class CustomAdapter(Adapter):
    """A coding agent described only in the person's config.toml.

    The command is a list and is never passed to a shell. `{prompt}` and `{model}` are
    substituted as whole arguments. With output = "text", each stdout line is shown as it
    comes and token usage stays unavailable."""

    def __init__(self, name: str, settings: dict[str, Any] | None = None) -> None:
        super().__init__()
        from . import custom

        self.name = name
        self.settings = settings if settings is not None else custom.settings_of(name)
        self.bins = (str((self.settings.get("command") or ["agent"])[0]),)
        self.default_flags = []
        self.verified = "custom agent from config.toml"
        self._inner: Adapter | None = None
        output = str(self.settings.get("output") or "text")
        if output in _OUTPUT_ADAPTERS:
            self._inner = _OUTPUT_ADAPTERS[output]()
            self.usage = self._inner.usage

    def find_bin(self, configured: str = "") -> str | None:
        program = configured or str((self.settings.get("command") or [""])[0])
        return super().find_bin(program)

    def argv(self, binary: str, prompt: str, flags: list[str] | None = None, extra: list[str] | None = None) -> list[str]:
        from . import custom

        command = [str(x) for x in self.settings.get("command") or []]
        if command:
            command = [binary, *command[1:]]
        model = ""
        if extra and "--model" in extra:
            idx = extra.index("--model")
            if idx + 1 < len(extra):
                model = str(extra[idx + 1])
        return custom.build_argv(command, prompt, model)

    def env(self, base: dict | None = None) -> dict[str, str]:
        from . import custom

        return custom.pass_env_values([str(x) for x in self.settings.get("pass_env") or []], base)

    def state_dirs(self) -> list[Path]:
        from . import custom

        return custom.expand_state([str(x) for x in self.settings.get("state") or []])

    def sign_in_command(self) -> str:
        return "the sign-in command for " + self.name

    def sign_in_argv(self, binary: str) -> list[str] | None:
        check = [str(x) for x in self.settings.get("check") or []]
        if not check:
            return None
        if check[0] == self.bins[0] or Path(check[0]).name == Path(binary).name:
            return [binary, *check[1:]]
        found = shutil.which(check[0]) or check[0]
        return [found, *check[1:]]

    def mcp_list_argv(self, binary: str) -> list[str]:
        return [binary, "--help"]

    def parse_mcp_servers(self, text: str) -> list[tuple[str, str]] | None:
        return []

    def feed(self, line: str) -> list[str]:
        if self._inner is not None:
            chat = self._inner.feed(line)
            self.usage = self._inner.usage
            if self._inner.limit is not None:
                self.limit = self._inner.limit
            return chat
        text = line.rstrip("\n")
        return [text] if text.strip() else []

    def usage_so_far(self) -> dict:
        if self._inner is not None:
            return self._inner.usage_so_far()
        return dict(self.usage)


def adapter(name: str) -> Adapter:
    if name in ADAPTERS:
        return ADAPTERS[name]()
    from . import custom

    if custom.is_custom(name):
        return CustomAdapter(name)
    offered = ", ".join(config_offered())
    extra = custom.custom_names()
    if extra:
        offered += ", or a custom agent: " + ", ".join(extra)
    raise ValueError("The agent must be one of: " + offered + ".")


def config_offered() -> tuple[str, ...]:
    from . import config

    return config.OFFERED_AGENTS


def resolved_bin(binary: str) -> str:
    try:
        return str(Path(binary).resolve())
    except OSError:
        return binary


def program_version(binary: str) -> str:
    """The first line of `binary --version`, or "" when it cannot be read."""
    try:
        done = subprocess.run([resolved_bin(binary), "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    text = (done.stdout or done.stderr or "").strip()
    return text.splitlines()[0].strip() if text else ""


def is_grok_program(binary: str) -> bool:
    """True when the resolved program prints `grok <version>` for --version."""
    return bool(_GROK_VERSION.match(program_version(binary)))


def runtime_adapter(agent: str, binary: str = "") -> Adapter:
    """The adapter that matches the program trun will run. A machine still set to cursor keeps that name,
    but Grok Build behind cursor-agent is driven with Grok's flags and output."""
    from . import custom

    if custom.is_custom(agent):
        return CustomAdapter(agent)
    if agent == "grok" or (binary and is_grok_program(binary)):
        return GrokAdapter()
    return adapter(agent)


def program_stamp(binary: str) -> str:
    """Identity of the program behind an agent: resolved path plus --version."""
    return resolved_bin(binary) + "\0" + program_version(binary)


def looks_not_signed_in(text: str) -> bool:
    return bool(text and _NOT_SIGNED_IN.search(text))


def check_signed_in(agent: str, binary: str, env: dict[str, str] | None = None) -> tuple[bool | None, str]:
    """(True, "") signed in; (False, hint) not signed in; (None, why) when the check cannot tell.

    Uses a no-token status command where the agent has one. An API key in the environment counts as signed
    in for Grok Build. The key's value is never returned."""
    ad = runtime_adapter(agent, binary)
    source = os.environ if env is None else env
    from . import custom

    if custom.is_custom(agent):
        argv = ad.sign_in_argv(binary)
        if argv is None:
            return None, "Could not tell whether " + agent + " is signed in."
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=20,
                                  env=dict(source) if env is not None else None)
        except (OSError, subprocess.SubprocessError):
            return None, "Could not tell whether " + agent + " is signed in."
        if done.returncode == 0:
            return True, ""
        return False, ("The agent is not signed in. Run the agent's own sign-in, then `trun agent test "
                       + agent + "`.")
    grok = ad.name == "grok" or is_grok_program(binary)
    if grok:
        for key in ("XAI_API_KEY", "GROK_CODE_XAI_API_KEY", "CURSOR_API_KEY"):
            if str(source.get(key) or "").strip():
                return True, ""
        ad = GrokAdapter()
    argv = ad.sign_in_argv(binary)
    hint = "Run `" + ("grok login" if grok else ad.sign_in_command()) + "`."
    unknown = "Could not tell whether " + agent + " is signed in."
    if argv is None:
        return _grok_auth_fallback(grok, hint, unknown)
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=20,
                              env=dict(source) if env is not None else None)
    except (OSError, subprocess.SubprocessError):
        return _grok_auth_fallback(grok, hint, unknown)
    text = ((done.stdout or "") + "\n" + (done.stderr or "")).strip()
    if looks_not_signed_in(text):
        return False, "The agent is not signed in. " + hint
    if done.returncode != 0:
        return _grok_auth_fallback(grok, hint, unknown)
    if _SIGNED_IN.search(text) or '"loggedin": true' in text.lower() or '"logged_in": true' in text.lower():
        return True, ""
    if text:
        return True, ""
    return _grok_auth_fallback(grok, hint, unknown)


def _grok_auth_fallback(grok: bool, hint: str, unknown: str) -> tuple[bool | None, str]:
    """Grok has no documented no-token status command. Missing auth.json means not signed in.
    A present file means a login was saved. Never read the file."""
    if not grok:
        return None, unknown
    auth = grok_home() / "auth.json"
    try:
        present = auth.is_file()
    except OSError:
        return None, unknown
    if not present:
        return False, "The agent is not signed in. " + hint
    return True, ""


def prompt_for(brief: str, brief_path: str) -> str:
    """The brief itself, or a pointer to brief.md when it is too long for a command line."""
    if len(brief.encode("utf-8")) <= MAX_ARG_PROMPT:
        return brief
    return (f"Your full instructions are in the file {brief_path} (too long to pass here). Read all of it first, "
            "then do exactly what it says, including the final `trun report` command.")


# --- browser MCP check ---------------------------------------------------------------------------------------

def known_browser_server(name: str) -> bool:
    lowered = name.strip().lower()
    return any(known in lowered for known in KNOWN_BROWSER_SERVERS)


def tools_can_browse(names: list[str]) -> bool:
    """True when the actions include opening a page and clicking."""
    return any(_OPEN_PAGE.search(n) for n in names) and any(_CLICK.search(n) for n in names)


def _parse_cursor_mcp_list(text: str) -> list[tuple[str, str]] | None:
    """cursor-agent 2026.12.23: `chrome-devtools: ready` or `<name>: Error: Connection failed`."""
    if "no mcp servers configured" in text.lower():
        return []
    servers: list[tuple[str, str]] = []
    saw = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ":" not in line:
            return None
        name, _, rest = line.partition(":")
        name, rest = name.strip(), rest.strip().lower()
        if not name:
            return None
        saw = True
        if rest == "ready" or rest.startswith("ready"):
            servers.append((name, "ready"))
        elif "fail" in rest or "error" in rest or "disabled" in rest:
            servers.append((name, "failed"))
        else:
            servers.append((name, "listed"))
    return servers if saw or not text.strip() else None


def _parse_cursor_mcp_tools(text: str) -> list[str] | None:
    """One `- click (…)` line per action (cursor-agent mcp list-tools)."""
    names: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("- "):
            token = line[2:].split("(", 1)[0].strip()
            if token:
                names.append(token)
    if names:
        return names
    if "Tools for " in text or text.strip() == "":
        return []
    return None


def _parse_claude_mcp_list(text: str) -> list[tuple[str, str]] | None:
    """claude 2.1.358: `name: command - ✔ Connected`, `✘ Failed to connect`, or `Not checked`."""
    stripped = text.strip()
    if not stripped:
        return None
    if "no mcp servers configured" in stripped.lower():
        return []
    servers: list[tuple[str, str]] = []
    understood = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.lower().startswith("checking mcp"):
            if line:
                understood = True
            continue
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        name, rest = name.strip(), rest.strip()
        if not name:
            continue
        low = rest.lower()
        if "not checked" in low:
            servers.append((name, "unchecked"))
            understood = True
        elif "failed to connect" in low or "connection error" in low or "✘" in rest:
            servers.append((name, "failed"))
            understood = True
        elif "connected" in low and "failed" not in low:
            servers.append((name, "ready"))
            understood = True
        elif "pending approval" in low or "needs authentication" in low or "disabled" in low:
            servers.append((name, "failed"))
            understood = True
        else:
            servers.append((name, "listed"))
            understood = True
    return servers if understood else None


def _parse_codex_mcp_list(text: str) -> list[tuple[str, str]] | None:
    """codex 0.44.0 `mcp list --json`: a JSON list of configured servers, with no health field."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        data = json.loads(stripped)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    servers: list[tuple[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            return None
        name = str(item.get("name") or "").strip()
        if not name:
            return None
        status = "listed"
        for key in ("status", "state", "health"):
            value = str(item.get(key) or "").strip().lower()
            if not value:
                continue
            if value in ("ready", "connected", "ok", "running"):
                status = "ready"
            elif "fail" in value or "error" in value or value in ("disabled",):
                status = "failed"
        if item.get("enabled") is False:
            status = "failed"
        servers.append((name, status))
    return servers


def _run_list(argv: list[str], env: dict[str, str], cwd: str | None, deadline: float) -> str | None:
    """Stdout of a list command, or None on error, time-out or a non-zero exit. Never raises. Stderr is dropped."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                env=env, cwd=cwd, start_new_session=True, text=True)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=remaining)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        return None
    if proc.returncode != 0:
        return None
    return out or ""


def detect_browser(agent: str, binary: str, env: dict[str, str] | None = None,
                   timeout: float | None = None, cwd: str | None = None) -> str:
    """The name of a working browser MCP server, or "" when there is none.

    Uses only the agent's own list commands. An error, a time-out or output that is not understood means no
    browser. The raw output is never returned: it can hold server addresses with tokens in them."""
    try:
        ad = runtime_adapter(agent, binary)
    except ValueError:
        return ""
    deadline = time.monotonic() + max(0.1, float(BROWSER_CHECK_SECONDS if timeout is None else timeout))
    run_env = dict(os.environ if env is None else env)
    start_cwd = cwd if cwd is not None else os.getcwd()
    listed = _run_list(ad.mcp_list_argv(binary), run_env, start_cwd, deadline)
    if listed is None:
        return ""
    servers = ad.parse_mcp_servers(listed)
    if servers is None:
        return ""
    if ad.mcp_retry_from_home(servers):
        home = str(Path.home())
        if home and home != start_cwd:
            again = _run_list(ad.mcp_list_argv(binary), run_env, home, deadline)
            if again is not None:
                parsed = ad.parse_mcp_servers(again)
                if parsed is not None:
                    servers = _merge_servers(servers, parsed)
    for name, status in servers:
        if status in ("failed", "unchecked"):
            continue
        tools_argv = ad.mcp_tools_argv(binary, name)
        if tools_argv is not None and status in ("ready", "listed"):
            tools_out = _run_list(tools_argv, run_env, start_cwd, deadline)
            if tools_out is not None:
                tools = ad.parse_mcp_tools(tools_out)
                if tools is not None:
                    if tools_can_browse(tools):
                        return name
                    continue  # actions listed: decide by them, not by the name
        # Claude must be Connected. Codex 0.44.0 only lists what is configured, so a known name is enough.
        if known_browser_server(name) and (status == "ready" or (status == "listed" and ad.name == "codex")):
            return name
        if known_browser_server(name) and status == "listed" and ad.mcp_tools_argv(binary, name) is not None:
            return name  # listed the server but listing its actions failed
    return ""


def _merge_servers(first: list[tuple[str, str]], second: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Prefer a checked status over Not checked when Claude is listed from two folders."""
    rank = {"ready": 3, "listed": 2, "failed": 1, "unchecked": 0}
    best: dict[str, str] = {}
    order: list[str] = []
    for name, status in [*first, *second]:
        if name not in best:
            order.append(name)
            best[name] = status
        elif rank.get(status, 0) > rank.get(best[name], 0):
            best[name] = status
    return [(name, best[name]) for name in order]
