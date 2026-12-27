"""An agent's own usage limit (session, weekly, or another plan limit), and the pause shared on this machine.

Each adapter records a UsageLimit when the agent program itself reports that the account cannot continue.
The same words in a ticket, a tool result or a normal answer are ignored. A short "too many requests" or
"overloaded" error is not this limit.

The pause lives in TRUN_HOME/limits.json, keyed by agent, so every `trun work` on this machine that uses
that agent waits together. The file holds the kind and the reset time only: never the account, plan or amounts.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from . import config

UNKNOWN_WAIT = 15 * 60.0
UNKNOWN_WAIT_MAX = 60 * 60.0
JITTER_MIN = 5.0
JITTER_MAX = 30.0
PING_SECONDS = 5 * 60.0  # stay under presence CONNECTED_SECONDS (7 min) while paused

_now = time.time  # tests replace this together with main._now

AGENT_NAMES = {"claude": "Claude", "grok": "Grok Build", "codex": "Codex", "cursor": "Cursor"}

_AP = r"['\u2019]"  # straight or curly apostrophe

# Claude Code 2.1.358 binary and https://code.claude.com/docs/en/errors (usage-limit messages).
_CLAUDE_SESSION = re.compile(rf"You{_AP}ve hit your session limit", re.I)
_CLAUDE_WEEKLY = re.compile(rf"You{_AP}ve hit your weekly limit", re.I)
_CLAUDE_OPUS = re.compile(rf"You{_AP}ve hit your Opus limit", re.I)
_CLAUDE_SONNET = re.compile(rf"You{_AP}ve hit your Sonnet limit", re.I)
# Official errors page and Claude Code 2.1.358: spend / usage / generic account limits.
_CLAUDE_OTHER = re.compile(
    rf"You{_AP}ve hit your (?:"
    r"monthly spend limit|individual spend limit|org's monthly spend limit|"
    r"channel's monthly spend limit|individual usage limit|usage limit|limit\b)"
    rf"|You{_AP}ve hit your team's shared budget",
    re.I,
)
_CLAUDE_RESET = re.compile(
    r"resets\s+(?:(?P<dow>Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)",
    re.I,
)
_CLAUDE_KIND = {
    "five_hour": ("session", ""),
    "seven_day": ("weekly", ""),
    "seven_day_opus": ("other", "opus"),
    "seven_day_sonnet": ("other", "sonnet"),
}

# Codex 0.44.0: rust-v0.44.0 codex-rs/core/src/error.rs UsageLimitReachedError.
_CODEX_LIMIT = re.compile(rf"You{_AP}ve hit your usage limit", re.I)
_CODEX_IN = re.compile(
    r"(?:or )?try again in (?:(?P<d>\d+)\s+days?)?\s*(?:(?P<h>\d+)\s+hours?)?\s*"
    r"(?:(?P<m>\d+)\s+minutes?)?",
    re.I,
)
_CODEX_SOON = re.compile(r"try again in less than a minute", re.I)

# Grok Build 2.0.25 binary. Official headless docs name {"type":"error","message"} and result.is_error,
# not these sentences. Rate-limit copy is listed so it is never treated as this limit.
GROK_USAGE = (
    "You've reached your free Grok Build usage limit for now",
    "You’ve reached your free Grok Build usage limit for now",
    "You hit your free usage limit",
    "You hit your weekly limit",
    "You've hit the credit limit for your plan",
    "You’ve hit the credit limit for your plan",
    "You've hit your spending cap",
    "You’ve hit your spending cap",
)
GROK_RATE = (
    "You've hit the rate limit for your plan",
    "You’ve hit the rate limit for your plan",
    "You've hit your team's API rate limit",
    "You’ve hit your team's API rate limit",
)


@dataclass
class UsageLimit:
    kind: str  # session | weekly | other
    resets_at: float | None = None  # unix seconds, when known
    model: str = ""  # opus | sonnet when the limit is that family only
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "resets_at": self.resets_at, "model": self.model, "message": self.message}


def agent_title(agent: str) -> str:
    return AGENT_NAMES.get(agent, agent)


def kind_words(kind: str) -> str:
    if kind == "session":
        return "session limit"
    if kind == "weekly":
        return "weekly limit"
    return "usage limit"


def format_when(epoch: float, now: float | None = None) -> str:
    """Local clock time, with the date when it is not today."""
    now = _now() if now is None else now
    when = datetime.fromtimestamp(epoch)
    today = datetime.fromtimestamp(now).date()
    clock = when.strftime("%H:%M")
    if when.date() == today:
        return clock
    return when.strftime("%Y-%m-%d ") + clock


def reached_message(agent: str, pause: dict, now: float | None = None) -> str:
    title = agent_title(agent)
    kind = kind_words(str(pause.get("kind") or "other"))
    until = pause.get("resets_at") if pause.get("resets_at") else pause.get("until")
    if pause.get("unknown"):
        wait = int(pause.get("wait") or UNKNOWN_WAIT)
        minutes = max(1, wait // 60)
        return (f"{title}'s {kind} is reached. The reset time is unknown. "
                f"Trying again in {minutes} minutes.")
    if isinstance(until, (int, float)) and until > 0:
        return f"{title}'s {kind} is reached. It resets at {format_when(float(until), now)}. Continuing then."
    return f"{title}'s {kind} is reached."


def status_line(agent: str, pause: dict, now: float | None = None) -> str:
    title = agent_title(agent)
    kind = kind_words(str(pause.get("kind") or "other"))
    until = pause.get("resets_at") if pause.get("resets_at") else pause.get("until")
    if pause.get("unknown"):
        return f"{title}'s {kind} is reached. The reset time is unknown."
    if isinstance(until, (int, float)) and until > 0:
        return f"{title}'s {kind} is reached. It resets at {format_when(float(until), now)}."
    return f"{title}'s {kind} is reached."


def release_reason(agent: str, limit: UsageLimit, machine: str, on_branch: bool, kept: bool = False) -> str:
    title = agent_title(agent)
    kind = kind_words(limit.kind)
    line = f"{title}'s {kind} was reached on {machine}."
    if on_branch:
        return line + " The work so far is on the branch."
    if kept:
        return line + " The workspace with the work so far was kept."
    return line


def jitter() -> float:
    return random.uniform(JITTER_MIN, JITTER_MAX)


def model_family(name: str) -> str:
    low = (name or "").lower()
    if "opus" in low:
        return "opus"
    if "sonnet" in low:
        return "sonnet"
    return ""


def job_blocked(pause: dict | None, kind: str, model: str, review_model: str) -> bool:
    """True when this job kind must wait. A model-only limit leaves the other configured model free."""
    if not pause:
        return False
    family = str(pause.get("model") or "")
    if not family:
        return kind != "merge"
    if kind == "merge":
        return False
    used = review_model if kind == "review" else model
    other = model_family(used)
    if not other:
        return True
    return other == family


# --- detection ------------------------------------------------------------------------------------------------

def claude_from_text(text: str, now: float | None = None) -> UsageLimit | None:
    if not text:
        return None
    if _CLAUDE_SESSION.search(text):
        kind, model = "session", ""
    elif _CLAUDE_WEEKLY.search(text):
        kind, model = "weekly", ""
    elif _CLAUDE_OPUS.search(text):
        kind, model = "other", "opus"
    elif _CLAUDE_SONNET.search(text):
        kind, model = "other", "sonnet"
    elif _CLAUDE_OTHER.search(text):
        kind, model = "other", ""
    else:
        return None
    return UsageLimit(kind, _claude_reset_from_text(text, now), model, text.strip()[:300])


def _claude_reset_from_text(text: str, now: float | None = None) -> float | None:
    match = _CLAUDE_RESET.search(text or "")
    if not match:
        return None
    now = _now() if now is None else now
    local = datetime.fromtimestamp(now)
    hour = int(match.group("h"))
    minute = int(match.group("m") or 0)
    ap = match.group("ap").lower()
    if hour == 12:
        hour = 0 if ap == "am" else 12
    elif ap == "pm":
        hour += 12
    if hour > 23 or minute > 59:
        return None
    target = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    dow = match.group("dow")
    if dow:
        names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        want = names.index(dow[:1].upper() + dow[1:3].lower())
        delta = (want - target.weekday()) % 7
        target = target + timedelta(days=delta)
        if target.timestamp() <= now:
            target = target + timedelta(days=7)
    elif target.timestamp() <= now:
        target = target + timedelta(days=1)
    return target.timestamp()


def claude_from_event(event: dict, now: float | None = None) -> UsageLimit | None:
    """Structured Claude Code fields first; official wording only on a program error."""
    kind = event.get("type")
    if kind == "rate_limit_event":
        info = event.get("rate_limit_info") if isinstance(event.get("rate_limit_info"), dict) else {}
        if str(info.get("status") or "") != "rejected":
            return None
        if info.get("isUsingOverage") is True:
            return None
        mapped = _CLAUDE_KIND.get(str(info.get("rateLimitType") or ""), ("other", ""))
        reset = _unix(info.get("resetsAt"))
        return UsageLimit(mapped[0], reset, mapped[1], "rate_limit_event rejected")
    if kind == "system" and event.get("subtype") == "api_retry":
        usage = event.get("usage_limit") if isinstance(event.get("usage_limit"), dict) else None
        if usage is None:
            return None  # a retry, including rate_limit / overloaded: the agent handles those itself
        mapped = _CLAUDE_KIND.get(str(usage.get("rate_limit_type") or ""), ("other", ""))
        return UsageLimit(mapped[0], _unix(usage.get("resets_at")), mapped[1], "usage_limit wait")
    if kind == "assistant" and (event.get("is_api_error_message") or event.get("error")):
        text = _assistant_text(event)
        found = claude_from_text(text, now)
        if found:
            return found
        # rate_limit / overloaded are retried by the agent; only a usage-limit error type counts.
        if str(event.get("error") or "") == "usage_limit_reached":
            return UsageLimit("other", None, "", text[:300])
        return None
    if kind == "result" and event.get("is_error"):
        return claude_from_text(str(event.get("result") or ""), now)
    return None


def _assistant_text(event: dict) -> str:
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    texts = []
    for part in message.get("content") or []:
        if isinstance(part, dict) and part.get("type") == "text":
            texts.append(str(part.get("text") or ""))
    return "\n".join(texts)


def _unix(value: Any) -> float | None:
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    if stamp > 1e12:  # milliseconds
        stamp = stamp / 1000.0
    return stamp if stamp > 0 else None


def codex_from_text(text: str, now: float | None = None) -> UsageLimit | None:
    if not text or not _CODEX_LIMIT.search(text):
        return None
    now = _now() if now is None else now
    if _CODEX_SOON.search(text):
        return UsageLimit("other", now + 60.0, "", text.strip()[:300])
    match = _CODEX_IN.search(text)
    if match and any(match.group(k) for k in ("d", "h", "m")):
        seconds = (int(match.group("d") or 0) * 86400 + int(match.group("h") or 0) * 3600
                   + int(match.group("m") or 0) * 60)
        return UsageLimit("other", now + seconds, "", text.strip()[:300])
    return UsageLimit("other", None, "", text.strip()[:300])


def grok_from_text(text: str) -> UsageLimit | None:
    if not text:
        return None
    low = text.lower()
    if any(s.lower() in low for s in GROK_RATE):
        return None
    if "you hit your weekly limit" in low:
        return UsageLimit("weekly", None, "", text.strip()[:300])
    if any(s.lower() in low for s in GROK_USAGE):
        return UsageLimit("other", None, "", text.strip()[:300])
    return None


def grok_from_event(event: dict) -> UsageLimit | None:
    kind = event.get("type")
    if kind == "error":
        return grok_from_text(str(event.get("message") or ""))
    if kind == "result" and event.get("is_error"):
        return grok_from_text(str(event.get("result") or event.get("message") or ""))
    return None


# --- the shared pause -----------------------------------------------------------------------------------------

def limits_path() -> Path:
    return config.home() / "limits.json"


def _lock_path() -> Path:
    return config.home() / ".limits.lock"


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    import fcntl

    config.ensure_home()
    with open(_lock_path(), "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read() -> dict[str, dict]:
    try:
        data = json.loads(limits_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _write(data: dict[str, dict]) -> None:
    config.ensure_home()
    path = limits_path()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".limits.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    os.chmod(path, 0o600)


def record(agent: str, limit: UsageLimit, now: float | None = None) -> dict:
    """Store or refresh the pause for this agent. Unknown reset: 15 min, then longer, up to 1 hour."""
    now = _now() if now is None else now
    with _locked():
        data = _read()
        previous = data.get(agent) or {}
        unknown = limit.resets_at is None
        wait = UNKNOWN_WAIT
        if unknown and previous.get("unknown"):
            wait = min(UNKNOWN_WAIT_MAX, float(previous.get("wait") or UNKNOWN_WAIT) * 2)
        until = (now + wait) if unknown else float(limit.resets_at) + jitter()
        entry = {
            "kind": limit.kind,
            "until": until,
            "resets_at": None if unknown else float(limit.resets_at),
            "unknown": unknown,
            "wait": wait if unknown else 0,
            "model": limit.model,
            "said": False,
        }
        data[agent] = entry
        _write(data)
        return dict(entry)


def current(agent: str, now: float | None = None) -> dict | None:
    """The active pause for this agent, or None when it has ended."""
    now = _now() if now is None else now
    with _locked():
        data = _read()
        entry = data.get(agent)
        if not entry:
            return None
        until = float(entry.get("until") or 0)
        if until and now >= until and not entry.get("unknown"):
            data.pop(agent, None)
            _write(data)
            return None
        if until and now >= until and entry.get("unknown"):
            return dict(entry)  # time to try again; the next limit hit grows the wait
        return dict(entry)


def ready_to_retry(agent: str, now: float | None = None) -> bool:
    """Unknown reset: the wait has passed, so try a job. Known reset: the pause is over."""
    now = _now() if now is None else now
    pause = current(agent, now)
    if pause is None:
        return True
    until = float(pause.get("until") or 0)
    return bool(pause.get("unknown") and until and now >= until)


def clear(agent: str) -> None:
    with _locked():
        data = _read()
        if data.pop(agent, None) is not None:
            _write(data)


def kept_limits_path() -> Path:
    return config.home() / "kept-limits.json"


def _kept_lock_path() -> Path:
    return config.home() / ".kept-limits.lock"


@contextlib.contextmanager
def _kept_locked() -> Iterator[None]:
    import fcntl

    config.ensure_home()
    with open(_kept_lock_path(), "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read_kept() -> dict[str, str]:
    try:
        data = json.loads(kept_limits_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}


def _write_kept(data: dict[str, str]) -> None:
    config.ensure_home()
    path = kept_limits_path()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".kept-limits.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    os.chmod(path, 0o600)


def _inside_work(path: Path) -> bool:
    try:
        resolved = path.resolve()
        resolved.relative_to(config.work_dir().resolve())
    except (OSError, ValueError):
        return False
    return resolved != config.work_dir().resolve()


def remember_kept(key: str, root: Path) -> None:
    """Remember the workspace kept after a usage-limit give-back, so the next run of this job continues there."""
    with _kept_locked():
        data = _read_kept()
        data[str(key)] = str(root)
        _write_kept(data)


def forget_kept(key: str) -> None:
    with _kept_locked():
        data = _read_kept()
        if data.pop(str(key), None) is not None:
            _write_kept(data)


def kept_workspace(key: str) -> Path | None:
    """The kept workspace for this job key, or None when it is gone or outside the work folder."""
    with _kept_locked():
        raw = _read_kept().get(str(key) or "")
        if not raw:
            return None
        root = Path(raw)
        if not root.is_dir() or not (root / "repo").is_dir() or not _inside_work(root):
            data = _read_kept()
            if data.pop(str(key), None) is not None:
                _write_kept(data)
            return None
        return root


def kept_roots() -> set[str]:
    with _kept_locked():
        found: set[str] = set()
        for raw in _read_kept().values():
            found.add(raw)
            try:
                found.add(str(Path(raw).resolve()))
            except OSError:
                pass
        return found


def until_iso(pause: dict | None) -> str:
    if not pause:
        return ""
    until = pause.get("resets_at") if pause.get("resets_at") else pause.get("until")
    if not isinstance(until, (int, float)) or until <= 0:
        return ""
    return datetime.fromtimestamp(float(until)).astimezone().isoformat(timespec="seconds")


def wait_seconds(pause: dict, now: float | None = None) -> float:
    """How long to sleep while paused: until the reset (or retry), at most PING_SECONDS so the board stays connected."""
    now = _now() if now is None else now
    until = float(pause.get("until") or 0)
    left = until - now if until else PING_SECONDS
    return max(1.0, min(left, PING_SECONDS))
