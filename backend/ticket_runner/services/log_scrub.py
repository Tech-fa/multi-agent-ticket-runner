"""Strip agent-host paths from text shared on the ticket log, and shorten blocked notes for the board."""

from __future__ import annotations

import re

from ..coerce import trim

# ~/.trun/work/<KEY>-<id>/ or /home/user/.trun/work/.../repo/ — keep the path under the clone.
_HOST_WORKSPACE = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.trun/work/[^/\s\"'`,:]+/(?:repo/)?",
    re.IGNORECASE,
)
_WIN_TRUN_WORKSPACE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:\\Users\\[^\\s\"'`,:]+\\.trun\\work\\[^\\s\"'`,:]+\\(?:repo\\)?",
    re.IGNORECASE,
)
_HOME_SEGMENT = re.compile(r"/(?:Users|home)/[^\s\"'`,:<>|/\\]+", re.IGNORECASE)
_WIN_HOME_SEGMENT = re.compile(r"(?<=[A-Za-z]:\\)Users\\[^\s\"'`,:<>|\\]+", re.IGNORECASE)
_TRUN_NOT_WORK = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.trun/(?!work(?:/|\s|$))[^\s\"'`,:]*",
    re.IGNORECASE,
)
_CURSOR = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.cursor/[^\s\"'`,:]*",
    re.IGNORECASE,
)
_CURSOR_PROJECT_USER = re.compile(r"\.cursor/projects/Users-[^/\s\"'`,:]+", re.IGNORECASE)
_TILDE_PATH = re.compile(r"~(?:/[^\s\"'`,:<>|]+)+")

_BOARD_LOG_SEPARATORS = (
    "\n\nThe agent's last output:\n",
    "\n\nThe last lines of its log:\n",
)
_BOARD_NOTE_MAX = 400


def scrub_host_paths(text: str) -> str:
    """Remove host-specific prefixes from paths; leave repo-relative paths when under a trun workspace."""
    if text == "":
        return text
    text = _HOST_WORKSPACE.sub("", text)
    text = _WIN_TRUN_WORKSPACE.sub("", text)
    text = _TRUN_NOT_WORK.sub("[trun]", text)
    text = _CURSOR.sub("[cursor]", text)
    text = _CURSOR_PROJECT_USER.sub(".cursor/projects/[home]", text)
    text = _HOME_SEGMENT.sub("[home]", text)
    text = _WIN_HOME_SEGMENT.sub("Users\\[home]", text)
    text = _TILDE_PATH.sub("[home]", text)
    return text


def _clip(text: str, limit: int = _BOARD_NOTE_MAX) -> str:
    text = trim(text)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _is_runner_instruction(block: str) -> bool:
    lowered = block.lower()
    return any(
        needle in lowered
        for needle in (
            "continue the existing branch",
            "do not start the ticket over",
            "sent back by the checker",
            "start the ticket over",
        )
    )


def board_help_note(note: str, status: str) -> str:
    """A short blocked reason for the board card; the full note stays in the database and on the Log page."""
    note = trim(note)
    if status != "need_help" or note == "":
        return note
    short = note
    for sep in _BOARD_LOG_SEPARATORS:
        if sep in short:
            short = short.split(sep, 1)[0].rstrip()
    if " Last log: " in short:
        short = short.rsplit(" Last log: ", 1)[0].rstrip()
    for pat in (
        r"\*\*Blocked on\*\*:\s*(.+?)(?:\n\n\*\*|\Z)",
        r"(?m)^Blocked on:\s*(.+?)(?:\n\n|\Z)",
    ):
        match = re.search(pat, short, re.S | re.I)
        if match:
            return _clip(trim(match.group(1)).split("\n\n")[0])
    for block in reversed(short.split("\n\n")):
        piece = trim(block)
        match = re.match(
            r"(?:Implementation|Review|Draft) stuck, attempt \d+ of \d+ \([^)]+\):\s*(.+)",
            piece,
            re.S,
        )
        if match:
            body = trim(match.group(1)).split("\n\n")[0]
            return _clip(body)
    lowered = short.lower()
    if "job lease expired" in lowered or "no heartbeat from the agent" in lowered:
        sentence = re.split(r"(?<=[.!?])\s+", short, maxsplit=1)[0]
        return _clip(sentence)
    for block in reversed(short.split("\n\n")):
        piece = trim(block)
        if piece == "" or _is_runner_instruction(piece):
            continue
        if "agents in a row could not" in piece or "needs a person to look" in piece:
            continue
        if len(piece) <= _BOARD_NOTE_MAX:
            return piece
        return _clip(piece.split("\n")[0])
    return _clip(short.split("\n\n")[-1])