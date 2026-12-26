"""Each agent adapter: its command line, and the usage and chat lines it reads from recorded output.

Fixtures (tests/fixtures):
- *_real_*.jsonl are real recordings made on 2026-12-16 (paths replaced by /home/dev/…, Claude's init line
  trimmed to a few fields): cursor-agent 2026.12.14 (two successful runs), Claude Code 2.1.349 and codex-cli
  0.44.0 (both: the session's sign-in had expired, so they show the event shapes of a failed run).
- *_documented_*.jsonl are written from the documented stream formats (Claude Code stream-json, codex exec
  --json, and codex's older token_count event), because no signed-in run could be recorded here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trun_cli import adapters

FIX = Path(__file__).parent / "fixtures"


def feed(adapter, name):
    chat = []
    for line in (FIX / name).read_text().splitlines():
        chat += adapter.feed(line)
    return chat, adapter.usage_so_far()


def test_argv_for_each_agent():
    assert adapters.adapter("claude").argv("/bin/claude", "BRIEF") == [
        "/bin/claude", "-p", "BRIEF", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions"]
    assert adapters.adapter("cursor").argv("/bin/cursor-agent", "BRIEF", extra=["--model", "x"]) == [
        "/bin/cursor-agent", "-p", "--force", "--trust", "--output-format", "stream-json", "--model", "x", "BRIEF"]
    assert adapters.adapter("grok").argv("/bin/grok", "BRIEF", extra=["--model", "x"]) == [
        "/bin/grok", "-p", "BRIEF", "--always-approve", "--trust", "--output-format", "stream-json", "--model", "x"]
    assert adapters.adapter("codex").argv("/bin/codex", "BRIEF") == [
        "/bin/codex", "exec", "--json", "--dangerously-bypass-approvals-and-sandbox", "BRIEF"]
    assert adapters.adapter("claude").argv("c", "B", flags=["--x"], extra=["--y"]) == ["c", "-p", "B", "--x", "--y"]
    with pytest.raises(ValueError):
        adapters.adapter("gemini")


def test_long_briefs_are_passed_as_a_file_pointer():
    assert adapters.prompt_for("short", "/w/brief.md") == "short"
    assert "/w/brief.md" in adapters.prompt_for("x" * 200_000, "/w/brief.md")


def test_claude_documented_session_usage_and_chat():
    chat, usage = feed(adapters.adapter("claude"), "claude_documented_session.jsonl")
    # The result's modelUsage (every model, subagents too) replaces the per-message sum.
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"], usage["cache_write_tokens"]) == (135, 150, 6700, 400)
    assert usage["cost_usd"] == pytest.approx(0.4213) and usage["model"] == "claude-opus-5-5" and usage["source"] == "measured"
    events = [json.loads(c) for c in chat]
    assert events[0] == {"type": "assistant", "message": {"content": [{"type": "text", "text": "I will read the cart code first."}]}}
    assert {"type": "tool_call", "tool_call": {"BashToolCall": {"args": {"command": "npm test"}}}} in events
    assert {"type": "tool_call", "tool_call": {"EditToolCall": {"args": {"path": "src/cart.ts"}}}} in events
    assert events[-1] == {"type": "result", "result": "Done: the empty cart shows a message."}
    assert not any("tool_result" in c for c in chat)


def test_claude_running_sum_before_the_result_counts_each_message_once():
    a = adapters.adapter("claude")
    lines = (FIX / "claude_documented_session.jsonl").read_text().splitlines()[:-1]
    for line in lines:
        a.feed(line)
    u = a.usage_so_far()
    # msg_01 twice (last one counts: 10/40/2000/300), msg_02 20/60/2300/100, msg_03 5/30/2400/0.
    assert (u["input_tokens"], u["output_tokens"], u["cache_read_tokens"], u["cache_write_tokens"]) == (35, 130, 6700, 400)


def test_claude_real_failed_run_is_measured_as_zero():
    chat, usage = feed(adapters.adapter("claude"), "claude_real_auth_failure.jsonl")
    assert usage["source"] == "measured" and usage["input_tokens"] == usage["output_tokens"] == 0
    assert usage["model"] == "claude-opus-5-5"  # from the init event; "<synthetic>" is not a model
    assert any("Failed to authenticate" in c for c in chat)


def test_cursor_real_recordings():
    chat, usage = feed(adapters.adapter("cursor"), "cursor_real_ok.jsonl")
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"], usage["cache_write_tokens"]) == (7647, 39, 4608, 0)
    assert usage["model"] == "Composer 2.5 Fast" and usage["source"] == "measured" and usage["cost_usd"] is None
    assert [json.loads(c)["type"] for c in chat] == ["assistant", "result"]  # no thinking deltas, no echoed prompt
    chat, usage = feed(adapters.adapter("cursor"), "cursor_real_tool.jsonl")
    events = [json.loads(c) for c in chat]
    assert events[0] == {"type": "tool_call", "tool_call": {"readToolCall": {"args": {"path": "a.txt"}}}}
    assert usage["output_tokens"] == 125 and usage["cache_read_tokens"] == 17024


def test_cursor_without_usage_is_unavailable():
    a = adapters.adapter("cursor")
    a.feed(json.dumps({"type": "result", "subtype": "success", "result": "ok"}))
    assert a.usage_so_far()["source"] == "unavailable"


def test_codex_documented_session():
    chat, usage = feed(adapters.adapter("codex"), "codex_documented_session.jsonl")
    # Two turns; cached tokens are stored apart from input.
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"]) == (24763 - 24448 + 1000, 132, 24448)
    events = [json.loads(c) for c in chat]
    assert events[0] == {"type": "tool_call", "tool_call": {"shellToolCall": {"args": {"command": "bash -lc 'npm test'"}}}}
    assert {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done: the empty cart shows a message."}]}} in events


def test_codex_legacy_token_count_and_real_failure():
    chat, usage = feed(adapters.adapter("codex"), "codex_documented_legacy.jsonl")
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"]) == (3000, 400, 6000)
    assert json.loads(chat[0])["type"] == "assistant" and json.loads(chat[1])["type"] == "tool_call"
    chat, usage = feed(adapters.adapter("codex"), "codex_real_auth_failure.jsonl")
    assert usage["source"] == "unavailable" and chat[-1] == "Codex error: Failed to refresh token: 401 Unauthorized"


def test_plain_text_lines_are_notes():
    assert adapters.adapter("claude").feed("npm WARN deprecated") == ["npm WARN deprecated"]
    assert adapters.adapter("claude").feed("   ") == []


def test_grok_documented_stream_json_and_cursor_recordings():
    chat, usage = feed(adapters.adapter("grok"), "grok_documented_session.jsonl")
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"], usage["cache_write_tokens"]) == (30, 7, 60, 10)
    assert usage["model"] == "grok-4" and usage["source"] == "measured"
    events = [json.loads(c) for c in chat]
    assert events[0] == {"type": "assistant", "message": {"content": [{"type": "text", "text": "Listing them."}]}}
    assert {"type": "tool_call", "tool_call": {"shellToolCall": {"args": {"command": "ls"}}}} in events
    assert {"type": "tool_call", "tool_call": {"readToolCall": {"args": {"path": "src/main.rs"}}}} in events
    assert any("web_search" in c for c in chat)
    assert events[-1]["type"] == "result"
    chat, usage = feed(adapters.adapter("grok"), "cursor_real_ok.jsonl")
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"]) == (7647, 39, 4608)
    chat, usage = feed(adapters.adapter("cursor"), "cursor_real_tool.jsonl")
    assert usage["output_tokens"] == 125
