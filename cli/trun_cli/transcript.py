"""Usage of an interactive (`trun next`) job done in Claude Code: read from that session's local transcript.

Claude Code keeps each session as JSON lines in ~/.claude/projects/<the session's folder, with every character
that is not a letter, digit or '-' turned into '-'>/<session>.jsonl, and the session's subagents in
<session>/subagents/ beside it. trun sums the usage of the assistant messages (each message once) written while the
job was open, for the sessions started in the job's workspace and for the session that drives the job from another
folder. Claude Code gives the commands it runs the id of their session, which is how trun knows the driving one.
Only the counts are sent, never the content.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Collection, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"


def epoch(stamp: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def current_session() -> str:
    """The id of the Claude Code session that runs this command, or ""."""
    session = os.environ.get(SESSION_VARIABLE, "")
    return session if re.fullmatch(r"[A-Za-z0-9-]+", session) else ""


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", "") or Path.home() / ".claude")


def project_dir_name(folder: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "-", folder)


def _sessions_in(folders: list[Path]) -> dict[str, list[Path]]:
    """{session id: its transcripts} of the sessions started in these folders."""
    names = {project_dir_name(spelling) for folder in folders for spelling in (str(folder), os.path.realpath(folder))}
    found: dict[str, list[Path]] = {}
    for name in sorted(names):
        for path in (claude_dir() / "projects" / name).glob("*.jsonl"):
            found.setdefault(path.stem, []).append(path)
    return found


def _messages(path: Path, since: float) -> Iterator[dict]:
    """The assistant messages of a transcript and of its subagents."""
    for part in [path, *(path.parent / path.stem / "subagents").rglob("*.jsonl")]:
        try:
            if part.stat().st_mtime < since:
                continue
            lines = part.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("type") == "assistant" and isinstance(entry.get("message"), dict):
                yield entry


def usage_from_transcripts(folders: list[Path], since: float, until: float, driver: str = "",
                           shared: Collection[str] = ()) -> dict | None:
    """The tokens used from since to until by the sessions started in folders and by the session driver.

    shared holds the sessions that had another job open at the same time ("" for one trun does not know). Their
    tokens cannot be split between the jobs, so nothing is returned then, nor when no session is found."""
    sessions = _sessions_in(folders)
    if driver and driver not in sessions:
        if "" in shared:
            return None
        sessions[driver] = list((claude_dir() / "projects").glob(f"*/{driver}.jsonl"))
    if any(session in shared for session in sessions):
        return None
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
    seen: set[str] = set()
    models: dict[str, int] = {}
    for entry in (e for paths in sessions.values() for path in paths for e in _messages(path, since)):
        message = entry["message"]
        usage = message.get("usage")
        model = str(message.get("model") or "")
        written = epoch(entry.get("timestamp"))
        if not isinstance(usage, dict) or model.startswith("<") or written is None or not since <= written <= until:
            continue
        mid = str(message.get("id") or "") + ":" + str(entry.get("requestId") or "")
        if mid in seen:
            continue
        seen.add(mid)
        totals["input_tokens"] += int(usage.get("input_tokens") or 0)
        totals["output_tokens"] += int(usage.get("output_tokens") or 0)
        totals["cache_read_tokens"] += int(usage.get("cache_read_input_tokens") or 0)
        totals["cache_write_tokens"] += int(usage.get("cache_creation_input_tokens") or 0)
        if model:
            models[model] = models.get(model, 0) + 1
    if not seen:
        return None
    return {**totals, "model": max(models, key=lambda m: models[m]) if models else "", "source": "measured"}
