"""Usage of an interactive (`trun next`) job done in Claude Code: read from that session's local transcript.

Claude Code keeps each session as JSON lines in ~/.claude/projects/<the session's folder, with every character
that is not a letter, digit or '-' turned into '-'>/<session>.jsonl. trun sums the usage of the assistant
messages (each message once) of the transcripts written since the job started, for sessions started in the
workspace. Only the counts are sent, never the content.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", "") or Path.home() / ".claude")


def project_dir_name(folder: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "-", folder)


def usage_from_transcripts(folders: list[Path], since: float) -> dict | None:
    names = set()
    for folder in folders:
        for spelling in {str(folder), os.path.realpath(folder)}:
            names.add(project_dir_name(spelling))
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
    seen: set[str] = set()
    models: dict[str, int] = {}
    found = False
    for name in names:
        root = claude_dir() / "projects" / name
        if not root.is_dir():
            continue
        for path in root.glob("*.jsonl"):
            try:
                if path.stat().st_mtime < since:
                    continue
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "assistant":
                    continue
                message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
                usage = message.get("usage")
                model = str(message.get("model") or "")
                if not isinstance(usage, dict) or model.startswith("<"):
                    continue
                mid = str(message.get("id") or "") + ":" + str(entry.get("requestId") or "")
                if mid in seen:
                    continue
                seen.add(mid)
                found = True
                totals["input_tokens"] += int(usage.get("input_tokens") or 0)
                totals["output_tokens"] += int(usage.get("output_tokens") or 0)
                totals["cache_read_tokens"] += int(usage.get("cache_read_input_tokens") or 0)
                totals["cache_write_tokens"] += int(usage.get("cache_creation_input_tokens") or 0)
                if model:
                    models[model] = models.get(model, 0) + 1
    if not found:
        return None
    return {**totals, "model": max(models, key=lambda m: models[m]) if models else "", "source": "measured"}
